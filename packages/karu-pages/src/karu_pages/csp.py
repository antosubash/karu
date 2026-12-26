"""The Content-Security-Policy of pages that show builder blocks."""

from __future__ import annotations

from collections.abc import Sequence

from karu import services_of
from karu.middleware import Next, SecurityHeaders
from karu.web import BUILT_IN_STYLE_SOURCE, Request, Response

from karu_pages.blocks import player_hosts
from karu_pages.settings import Settings


def _frame_src(allowed_embed_hosts: Sequence[str], frame_self: bool) -> str:
    hosts = sorted(
        f"https://{host}"
        for host in player_hosts(allowed_embed_hosts)
        if host and " " not in host and ";" not in host
    )
    sources = ["'self'", *hosts] if frame_self else hosts
    return "frame-src " + " ".join(sources) if sources else "frame-src 'none'"


def page_csp(
    allowed_embed_hosts: Sequence[str], *, editor: bool = False, frame_self: bool = False
) -> str:
    """Return the policy of a public page, or of an editor, which nothing may frame."""
    policy = (
        "default-src 'self'; script-src 'self'; "
        f"style-src 'self' {BUILT_IN_STYLE_SOURCE}; "
        "img-src 'self' https: http: data:; media-src 'self' https: http:; "
        f"{_frame_src(allowed_embed_hosts, frame_self)}; "
        "object-src 'none'; base-uri 'none'; form-action 'self'"
    )
    return policy + "; frame-ancestors 'none'" if editor else policy


class PageSecurityHeaders:
    """``SecurityHeaders`` for another package's pages that show builder blocks.

    It reads ``allowed_embed_hosts`` when the request arrives, so that it follows the
    ``PagesPackage`` of the app, whoever registered it. Unlike the builder's own pages, these
    may also frame the app itself, as for a component of the app that shows one of its pages.
    """

    def __init__(self, *, editor: bool = False) -> None:
        self._editor = editor

    async def handle(self, request: Request, next: Next) -> Response:
        hosts = services_of(Settings).allowed_embed_hosts
        headers = SecurityHeaders(
            frame_options="DENY" if self._editor else "SAMEORIGIN",
            content_security_policy=page_csp(hosts, editor=self._editor, frame_self=True),
        )
        return await headers.handle(request, next)
