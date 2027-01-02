"""``client.inertia()``: TestClient proxy sending Inertia headers with the live asset version."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Never
from urllib.parse import unquote

from karu.testing._helpers import refuse_positional_body

if TYPE_CHECKING:
    from karu.testing.client import TestClient
    from karu.testing.web import TestResponse

__all__ = ["InertiaClient"]

_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _csv(value: str | Sequence[str] | None) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) else ",".join(value)


class InertiaClient:
    """Send requests as an Inertia client visit (``X-Inertia`` + current ``X-Inertia-Version``).

    ``only``/``except_`` make a partial reload and need ``component`` (the page being reloaded);
    ``error_bag`` sets ``X-Inertia-Error-Bag``. When ``csrf=True`` (the default), state-changing
    requests mirror the ``XSRF-TOKEN`` cookie into ``X-XSRF-TOKEN`` just like Inertia's browser
    client unless the caller passes an ``X-XSRF-TOKEN`` header explicitly.
    """

    def __init__(
        self,
        client: TestClient,
        *,
        component: str | None = None,
        only: str | Sequence[str] | None = None,
        except_: str | Sequence[str] | None = None,
        error_bag: str | None = None,
        csrf: bool = True,
    ) -> None:
        if (only is not None or except_ is not None) and not component:
            raise TypeError("client.inertia(only=/except_=) needs component= (the page reloaded).")
        self._client = client
        self._csrf = csrf
        extra: dict[str, str] = {}
        if component and (only is not None or except_ is not None):
            extra["X-Inertia-Partial-Component"] = component
        if (data := _csv(only)) is not None:
            extra["X-Inertia-Partial-Data"] = data
        if (excluded := _csv(except_)) is not None:
            extra["X-Inertia-Partial-Except"] = excluded
        if error_bag:
            extra["X-Inertia-Error-Bag"] = error_bag
        self._extra = extra

    def _xsrf_token(self, kwargs: dict[str, Any]) -> str | None:
        req_cookies = kwargs.get("cookies")
        if isinstance(req_cookies, Mapping):
            raw = req_cookies.get("XSRF-TOKEN")
            if isinstance(raw, str) and raw:
                return raw
        return self._client.cookies.get("XSRF-TOKEN")

    def _merge_headers(self, method: str, kwargs: dict[str, Any]) -> dict[str, Any]:
        headers = self._client.inertia_headers(self._extra)
        headers.update(dict(kwargs.get("headers") or {}))
        if (
            self._csrf
            and method.upper() in _STATE_CHANGING_METHODS
            and not any(k.lower() == "x-xsrf-token" for k in headers)
        ):
            xsrf = self._xsrf_token(kwargs)
            if xsrf:
                headers["X-XSRF-TOKEN"] = unquote(xsrf)
        return {**kwargs, "headers": headers}

    async def request(self, method: str, url: str, **kwargs: Any) -> TestResponse:
        return await self._client.request(method, url, **self._merge_headers(method, kwargs))

    async def get(self, url: str, **kwargs: Any) -> TestResponse:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, *body: Never, **kwargs: Any) -> TestResponse:
        refuse_positional_body("post", body)
        return await self.request("POST", url, **kwargs)

    async def put(self, url: str, *body: Never, **kwargs: Any) -> TestResponse:
        refuse_positional_body("put", body)
        return await self.request("PUT", url, **kwargs)

    async def patch(self, url: str, *body: Never, **kwargs: Any) -> TestResponse:
        refuse_positional_body("patch", body)
        return await self.request("PATCH", url, **kwargs)

    async def delete(self, url: str, *body: Never, **kwargs: Any) -> TestResponse:
        refuse_positional_body("delete", body)
        return await self.request("DELETE", url, **kwargs)
