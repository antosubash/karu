"""Regression tests for OWASP hardening fixes in karu-pages."""

from __future__ import annotations

from typing import Any

from karu import App, Options
from karu.config import read_testing_env
from karu.web import Request
from karu.web.body import BoundedReceive
from starlette.datastructures import Headers

from karu_pages.forms import comes_from_this_site
from karu_pages.handlers.sessions import _within_prefix


async def _empty_receive() -> dict[str, Any]:
    return {"type": "http.request", "body": b"", "more_body": False}


async def test_comes_from_this_site_checks_origin_scheme() -> None:
    app = App(Options(env=read_testing_env({"APP_URL": "https://example.com"})))

    def _req(origin: str, *, is_secure: bool) -> Request:
        raw_headers = [(b"origin", origin.encode())]
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/_forms/contact/home",
            "query_string": b"",
            "headers": raw_headers,
        }
        return Request(
            scope,
            BoundedReceive(_empty_receive, max_bytes=1024),
            app=app,
            headers=Headers(raw=raw_headers),
            ip="127.0.0.1",
            is_secure=is_secure,
            host="example.com",
        )

    async with app.scope():
        assert comes_from_this_site(_req("https://example.com", is_secure=True)) is True
        assert comes_from_this_site(_req("http://example.com", is_secure=True)) is False
        assert comes_from_this_site(_req("https://evil.example", is_secure=True)) is False


def test_editor_within_prefix_rejects_outside_paths() -> None:
    assert _within_prefix("/pages/edit/1", "/pages") is True
    assert _within_prefix("/pages", "/pages") is True
    assert _within_prefix("/admin", "/pages") is False
    assert _within_prefix("/pages-other", "/pages") is False
    assert _within_prefix("//evil.example/pages", "/pages") is False
    assert _within_prefix("/pages/../admin", "/pages") is False
