"""TestClient mixin: Inertia visits, Precognition, and incremental streaming requests."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator, Mapping, MutableMapping, Sequence
from typing import TYPE_CHECKING, Any, cast

import httpx2

from karu.testing._helpers import PrecognitionClient
from karu.testing._inertia_client import InertiaClient
from karu.testing._streaming import StreamingTestResponse, open_stream

if TYPE_CHECKING:
    from karu.testing.client import TestClient
    from karu.testing.web import TestResponse

__all__ = ["ClientExtrasMixin"]


class ClientExtrasMixin:
    """Request helpers layered on ``TestClient.request`` and its in-process ASGI entry."""

    _app: Any

    def _require_http(self) -> httpx2.AsyncClient:  # pragma: no cover - TestClient overrides
        raise NotImplementedError

    async def _asgi_entry(  # pragma: no cover - TestClient overrides
        self, scope: MutableMapping[str, Any], receive: Any, send: Any
    ) -> None:
        raise NotImplementedError

    if TYPE_CHECKING:

        def _require_fakes_entered(self) -> None: ...

    def _record_cookie_expiries(self, response: httpx2.Response) -> None:  # pragma: no cover
        raise NotImplementedError

    def with_precognition(
        self, validate_only: str | Sequence[str] | None = None
    ) -> PrecognitionClient:
        return PrecognitionClient(cast("TestClient", self), validate_only)

    def inertia_headers(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        """Return Inertia request headers matching the app's current asset version."""
        headers: dict[str, str] = {"X-Inertia": "true"}
        version = self._app.inertia.version()
        if version:
            headers["X-Inertia-Version"] = version
        if extra:
            headers.update(extra)
        return headers

    def inertia(
        self,
        component: str | None = None,
        *,
        only: str | Sequence[str] | None = None,
        except_: str | Sequence[str] | None = None,
        error_bag: str | None = None,
        csrf: bool = True,
    ) -> InertiaClient:
        """Make Inertia visits: ``await client.inertia().get("/")`` (current version header).

        ``client.inertia("Posts/Index", only=["posts"]).get("/posts")`` (or
        ``component="Posts/Index"``) performs a partial reload. On state-changing requests
        (``POST``, ``PUT``, ``PATCH``, ``DELETE``), any ``XSRF-TOKEN`` cookie is mirrored into
        ``X-XSRF-TOKEN`` unless ``csrf=False`` or the header is supplied explicitly.
        """
        return InertiaClient(
            cast("TestClient", self),
            component=component,
            only=only,
            except_=except_,
            error_bag=error_bag,
            csrf=csrf,
        )

    @contextlib.asynccontextmanager
    async def stream(
        self, method: str, url: str, *, close_timeout: float = 5.0, **kwargs: Any
    ) -> AsyncGenerator[StreamingTestResponse]:
        """Open a request whose body is read incrementally (endless SSE streams included).

        ``async with client.stream("GET", "/events") as res: async for ev in res.sse(): ...``.
        Leaving the block disconnects the client, as a browser closing the tab would.
        """
        client = self._require_http()
        self._require_fakes_entered()
        request = client.build_request(method, url, **kwargs)
        async with open_stream(self._asgi_entry, request, close_timeout=close_timeout) as raw:
            client.cookies.extract_cookies(raw)
            self._record_cookie_expiries(raw)
            yield StreamingTestResponse(raw)

    async def unlock_site(
        self,
        password: str,
        *,
        path: str = "/_site_lock",
        next_url: str = "/",
    ) -> TestResponse:
        """Submit the ``SiteLock`` password with same-origin headers and keep the unlock cookie."""
        client = cast("TestClient", self)
        origin = client._base_url.rstrip("/")
        data: dict[str, str] = {"password": password}
        if next_url != "/":
            data["next"] = next_url
        return await client.post(
            path,
            data=data,
            headers={
                "Accept": "text/html",
                "Origin": origin,
                "Sec-Fetch-Site": "same-origin",
            },
        )
