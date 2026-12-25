"""``client.inertia()``: TestClient proxy sending Inertia headers with the live asset version."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Never

from karu.testing._helpers import refuse_positional_body

if TYPE_CHECKING:
    from karu.testing.client import TestClient
    from karu.testing.web import TestResponse

__all__ = ["InertiaClient"]


def _csv(value: str | Sequence[str] | None) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) else ",".join(value)


class InertiaClient:
    """Send requests as an Inertia client visit (``X-Inertia`` + current ``X-Inertia-Version``).

    ``only``/``except_`` make a partial reload and need ``component`` (the page being reloaded);
    ``error_bag`` sets ``X-Inertia-Error-Bag``.
    """

    def __init__(
        self,
        client: TestClient,
        *,
        component: str | None = None,
        only: str | Sequence[str] | None = None,
        except_: str | Sequence[str] | None = None,
        error_bag: str | None = None,
    ) -> None:
        if (only is not None or except_ is not None) and not component:
            raise TypeError("client.inertia(only=/except_=) needs component= (the page reloaded).")
        self._client = client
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

    def _merge_headers(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        headers = self._client.inertia_headers(self._extra)
        headers.update(dict(kwargs.get("headers") or {}))
        return {**kwargs, "headers": headers}

    async def request(self, method: str, url: str, **kwargs: Any) -> TestResponse:
        return await self._client.request(method, url, **self._merge_headers(kwargs))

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
