"""ContextVar-scoped HttpFake helper for intercepting outbound HTTP calls in tests."""

from __future__ import annotations

import fnmatch
import inspect
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar, Token
from typing import Any, Self

import httpx2

from karu.httpclient.response import HttpResponse
from karu.testing._predicates import call_predicate

__all__ = ["HttpFake", "current_http_fake"]

type HttpPredicate = str | Callable[[httpx2.Request, Any], bool] | Callable[[httpx2.Request], bool]
type HttpResponder = httpx2.Response | Callable[[httpx2.Request], Any]

_active_http_fake: ContextVar[HttpFake | None] = ContextVar("karu_http_fake", default=None)


def current_http_fake() -> HttpFake | None:
    """Return the active ``HttpFake`` in the current context, if any."""
    return _active_http_fake.get()


def _clone_response(resp: httpx2.Response) -> httpx2.Response:
    if getattr(resp, "_content", None) is not None:
        return httpx2.Response(
            status_code=resp.status_code,
            headers=resp.headers,
            content=resp.content,
        )
    return resp


class HttpFake:
    """Intercept ``karu.httpclient`` requests via a ContextVar-scoped mock transport."""

    def __init__(self) -> None:
        self._rules: list[tuple[str, HttpResponder]] = []
        self._prevent_stray = False
        self._recorded: list[tuple[httpx2.Request, HttpResponse | None]] = []
        self._tokens: list[Token[HttpFake | None]] = []

    def __enter__(self) -> Self:
        self._tokens.append(_active_http_fake.set(self))
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._tokens:
            _active_http_fake.reset(self._tokens.pop())

    def fake(
        self,
        pattern: str | Mapping[str, HttpResponder],
        responder_or_response: HttpResponder | None = None,
    ) -> Self:
        """Register wildcard URL pattern(s) mapped to a response or callable.

        ``fake("api.test/*", response)`` or a mapping, ``fake({"api.test/*": response, ...})``.
        """
        if isinstance(pattern, Mapping):
            for key, value in pattern.items():
                self._rules.append((key, value))
            return self
        if responder_or_response is None:
            raise TypeError("HttpFake.fake(pattern, response) requires a response or responder.")
        self._rules.append((pattern, responder_or_response))
        return self

    @staticmethod
    def response(
        body: str | bytes | dict[str, Any] | list[Any] = "",
        *,
        status: int = 200,
        headers: Mapping[str, str] | None = None,
        json: Any = None,
        text: str | None = None,
    ) -> httpx2.Response:
        """Build an ``httpx2.Response``; a ``dict``/``list`` first argument is sent as JSON."""
        if isinstance(body, (dict, list)) and json is None:
            json, body = body, ""
        if json is not None:
            return httpx2.Response(status_code=status, headers=headers, json=json)
        if text is not None:
            if body:
                raise ValueError("Pass either 'body' or 'text' to HttpFake.response(), not both.")
            return httpx2.Response(status_code=status, headers=headers, text=text)
        if isinstance(body, bytes):
            return httpx2.Response(status_code=status, headers=headers, content=body)
        return httpx2.Response(status_code=status, headers=headers, text=str(body))

    def sequence(
        self,
        responses: Sequence[httpx2.Response],
        *,
        pattern: str = "*",
        repeat_last: bool = False,
    ) -> Self:
        """Register an ordered sequence of responses for ``pattern``."""
        items = list(responses)
        if not items:
            raise ValueError("HttpFake.sequence() requires at least one response.")
        index = 0

        def _next(_request: httpx2.Request) -> httpx2.Response:
            nonlocal index
            if index < len(items):
                chosen = items[index]
                index += 1
                return _clone_response(chosen)
            if repeat_last:
                return _clone_response(items[-1])
            raise AssertionError(f"HTTP fake sequence exhausted for pattern {pattern!r}.")

        return self.fake(pattern, _next)

    def prevent_stray_requests(self, flag: bool = True) -> Self:
        """Fail when an outbound request does not match any registered rule."""
        self._prevent_stray = flag
        return self

    def transport(self) -> httpx2.MockTransport:
        """Return an ``httpx2.MockTransport`` bound to this fake."""
        return httpx2.MockTransport(self._handle)

    async def _handle(self, request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        matched_responder: HttpResponder | None = None
        for pattern, responder in self._rules:
            if fnmatch.fnmatchcase(url, pattern):
                matched_responder = responder
                break

        if matched_responder is None:
            if self._prevent_stray:
                raise AssertionError(f"Stray HTTP request prevented: {request.method} {url}")
            raw_resp = httpx2.Response(status_code=200, text="")
        elif isinstance(matched_responder, httpx2.Response):
            raw_resp = _clone_response(matched_responder)
        else:
            try:
                result: Any = matched_responder(request)
                if inspect.isawaitable(result):
                    result = await result
                raw_resp = result
            except httpx2.TransportError:
                self._recorded.append((request, None))
                raise

        recorded_resp = HttpResponse(_clone_response(raw_resp))
        self._recorded.append((request, recorded_resp))
        return raw_resp

    def recorded(self) -> list[tuple[httpx2.Request, HttpResponse | None]]:
        """Return a snapshot list of ``(request, response)`` pairs (response is None on error)."""
        return list(self._recorded)

    @staticmethod
    def _matches(
        predicate: HttpPredicate,
        request: httpx2.Request,
        response: HttpResponse | None,
        *,
        include_errors: bool = False,
    ) -> bool:
        if isinstance(predicate, str):
            return fnmatch.fnmatchcase(str(request.url), predicate)
        if response is None and not include_errors:
            return False
        return call_predicate(predicate, request, response)

    def assert_sent(self, predicate: HttpPredicate, *, include_errors: bool = False) -> None:
        """Assert at least one recorded request matched ``predicate``."""
        if not any(
            self._matches(predicate, req, resp, include_errors=include_errors)
            for req, resp in self._recorded
        ):
            raise AssertionError(f"Expected HTTP request matching {predicate!r} to be sent.")

    def assert_sent_count(self, count: int) -> None:
        """Assert exactly ``count`` requests were recorded."""
        actual = len(self._recorded)
        if actual != count:
            raise AssertionError(f"Expected {count} HTTP request(s) to be sent, got {actual}.")

    def assert_not_sent(self, predicate: HttpPredicate, *, include_errors: bool = False) -> None:
        """Assert no recorded request matched ``predicate``."""
        if any(
            self._matches(predicate, req, resp, include_errors=include_errors)
            for req, resp in self._recorded
        ):
            raise AssertionError(f"Expected no HTTP request matching {predicate!r} to be sent.")

    def assert_nothing_sent(self) -> None:
        """Assert no outbound HTTP requests were recorded."""
        if self._recorded:
            urls = ", ".join(str(req.url) for req, _ in self._recorded)
            raise AssertionError(f"Expected no HTTP requests to be sent, but saw: {urls}.")
