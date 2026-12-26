"""The Content-Security-Policy of pages that show builder blocks."""

from __future__ import annotations

from collections.abc import Sequence

from karu import services_of
from karu.middleware import Next, SecurityHeaders
from karu.web import Request, Response

from karu_pages.settings import Settings


def _frame_src(allowed_embed_hosts: Sequence[str]) -> str:
    hosts = sorted(
        {
            f"https://{host.strip().lower()}"
            for host in allowed_embed_hosts
            if host and host.strip() and " " not in host and ";" not in host
        }
    )
    return "frame-src " + " ".join(hosts) if hosts else "frame-src 'none'"


def page_csp(allowed_embed_hosts: Sequence[str], *, editor: bool = False) -> str:
    """Return the policy of a public page, or of an editor, which nothing may frame."""
    policy = (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' https: http: data:; media-src 'self' https: http:; "
        f"{_frame_src(allowed_embed_hosts)}; "
        "object-src 'none'; base-uri 'none'; form-action 'self'"
    )
    return policy + "; frame-ancestors 'none'" if editor else policy


class PageSecurityHeaders:
    """``SecurityHeaders`` for another package's pages that show builder blocks.

    It reads ``allowed_embed_hosts`` when the request arrives, so that it follows the
    ``PagesPackage`` of the app, whoever registered it.
    """

    def __init__(self, *, editor: bool = False) -> None:
        self._editor = editor

    async def handle(self, request: Request, next: Next) -> Response:
        hosts = services_of(Settings).allowed_embed_hosts
        headers = SecurityHeaders(
            frame_options="DENY" if self._editor else "SAMEORIGIN",
            content_security_policy=page_csp(hosts, editor=self._editor),
        )
        return await headers.handle(request, next)
