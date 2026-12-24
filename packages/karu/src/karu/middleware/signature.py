"""Signed URL verification middleware operating on raw ASGI path/query bytes."""

from __future__ import annotations

from collections.abc import Sequence

from karu._internal.errors import InvalidSignatureError
from karu._internal.scope import get_attr_without_masking
from karu.middleware.base import Next
from karu.urls.generator import Generator
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["ValidateSignature"]


class ValidateSignature:
    """Reject unsigned, tampered, duplicate-parameter, or expired signed URLs with 403."""

    def __init__(
        self,
        generator: Generator | None = None,
        *,
        ignore: Sequence[str] = (),
    ) -> None:
        self._generator = generator
        self._ignore: tuple[str, ...] = tuple(ignore)

    async def handle(self, request: Request, next: Next) -> Response:
        gen = self._generator
        if gen is None:
            app_urls = (
                get_attr_without_masking(request.app, "urls") if request.app is not None else None
            )
            if isinstance(app_urls, Generator):
                gen = app_urls
        if gen is None:
            raise InvalidSignatureError("No URL generator configured for signature verification.")
        gen.verify_request(request, ignore=self._ignore)
        return await next(request)
