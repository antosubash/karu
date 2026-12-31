"""Tests for ValidateCSRFToken(origin_only=True, allow_same_site=...) without sessions."""

from __future__ import annotations

import pytest

from karu import Options, Routes
from karu.routing import Router
from karu.session import MemorySessionStore, StartSession, ValidateCSRFToken
from karu.testing import TestClient
from karu.web import Request, Response, text


def _make_app(csrf: ValidateCSRFToken, *, with_session: bool = False) -> Options:
    def bare_routes(r: Router) -> None:
        async def form(req: Request) -> Response:
            return text("form")

        async def submit(req: Request) -> Response:
            return text("sent")

        mw: tuple[object, ...] = (
            (StartSession(MemorySessionStore()), csrf) if with_session else (csrf,)
        )
        r.middleware(*mw).group(
            lambda g: (
                g.get("/contact", form),
                g.post("/contact", submit),
                g.post("/webhooks/stripe", submit),
            )
        )

    return Options(routes=Routes(bare=bare_routes))


@pytest.mark.asyncio
async def test_origin_only_protects_forms_without_a_session() -> None:
    opts = _make_app(ValidateCSRFToken(origin_only=True), with_session=False)
    async with TestClient(opts, base_url="http://example.com") as client:
        # GET works and sets no cookie.
        get_resp = (await client.get("/contact")).assert_ok()
        assert "set-cookie" not in get_resp.headers

        # POST with Sec-Fetch-Site: same-origin passes with no session or cookie.
        ok_resp = (
            await client.post("/contact", headers={"Sec-Fetch-Site": "same-origin"})
        ).assert_ok()
        assert "set-cookie" not in ok_resp.headers

        # POST with Sec-Fetch-Site: cross-site is rejected even with matching Origin.
        (
            await client.post(
                "/contact",
                headers={
                    "Sec-Fetch-Site": "cross-site",
                    "Origin": "http://example.com",
                },
            )
        ).assert_forbidden()

        # POST with Sec-Fetch-Site: same-site is rejected unless allow_same_site=True.
        (await client.post("/contact", headers={"Sec-Fetch-Site": "same-site"})).assert_forbidden()


@pytest.mark.asyncio
async def test_origin_only_allow_same_site() -> None:
    opts = _make_app(ValidateCSRFToken(origin_only=True, allow_same_site=True), with_session=False)
    async with TestClient(opts, base_url="http://example.com") as client:
        (await client.post("/contact", headers={"Sec-Fetch-Site": "same-site"})).assert_ok()
        (await client.post("/contact", headers={"Sec-Fetch-Site": "cross-site"})).assert_forbidden()


@pytest.mark.asyncio
async def test_origin_only_requires_single_matching_origin_without_fetch_metadata() -> None:
    origin_opts = _make_app(ValidateCSRFToken(origin_only=True), with_session=False)
    token_opts = _make_app(ValidateCSRFToken(), with_session=True)

    async with (
        TestClient(origin_opts, base_url="http://example.com:80") as origin_client,
        TestClient(
            token_opts,
            base_url="http://example.com:80",
            env={"SESSION_SECURE_COOKIE": "false"},
        ) as token_client,
    ):
        # Matching Origin passes for origin_only=True (strips default :80).
        (await origin_client.post("/contact", headers={"Origin": "http://example.com"})).assert_ok()

        # Token mode still rejects Origin-only without a CSRF token.
        token_resp = (
            await token_client.post("/contact", headers={"Origin": "http://example.com"})
        ).assert_status(419)
        token_resp.assert_header("x-csrf-error", "token-mismatch")

        # Missing, null, wrong scheme, wrong port, wrong host all fail.
        (await origin_client.post("/contact")).assert_forbidden()
        (await origin_client.post("/contact", headers={"Origin": "null"})).assert_forbidden()
        (
            await origin_client.post("/contact", headers={"Origin": "https://example.com"})
        ).assert_forbidden()
        (
            await origin_client.post("/contact", headers={"Origin": "http://example.com:8080"})
        ).assert_forbidden()
        (
            await origin_client.post("/contact", headers={"Origin": "http://other.test"})
        ).assert_forbidden()


@pytest.mark.asyncio
async def test_origin_only_rejects_duplicate_origin_or_fetch_headers() -> None:
    opts = _make_app(ValidateCSRFToken(origin_only=True), with_session=False)
    async with TestClient(opts, base_url="http://example.com") as client:
        raw_http = client._require_http()
        resp = await raw_http.post(
            "/contact",
            headers=[("origin", "http://example.com"), ("origin", "http://example.com")],
        )
        assert resp.status_code == 403

        resp2 = await raw_http.post(
            "/contact",
            headers=[("sec-fetch-site", "same-origin"), ("sec-fetch-site", "cross-site")],
        )
        assert resp2.status_code == 403


@pytest.mark.asyncio
async def test_origin_only_respects_except_patterns() -> None:
    opts = _make_app(
        ValidateCSRFToken(origin_only=True, except_=("webhooks/*",)), with_session=False
    )
    async with TestClient(opts, base_url="http://example.com") as client:
        (await client.post("/webhooks/stripe")).assert_ok()


@pytest.mark.asyncio
async def test_default_token_mode_does_not_bypass_on_sec_fetch_site() -> None:
    token_opts = _make_app(ValidateCSRFToken(), with_session=True)
    async with TestClient(
        token_opts,
        base_url="http://example.com",
        env={"SESSION_SECURE_COOKIE": "false"},
    ) as client:
        resp = await client.post("/contact", headers={"Sec-Fetch-Site": "same-origin"})
        resp.assert_status(419).assert_header("x-csrf-error", "token-mismatch")


@pytest.mark.asyncio
async def test_origin_only_handles_explicit_default_ports_and_rejects_paths() -> None:
    opts = _make_app(ValidateCSRFToken(origin_only=True), with_session=False)
    async with (
        TestClient(opts, base_url="http://example.com") as http_client,
        TestClient(opts, base_url="https://example.com") as https_client,
    ):
        (
            await http_client.post("/contact", headers={"Origin": "http://example.com:80"})
        ).assert_ok()
        (
            await https_client.post("/contact", headers={"Origin": "https://example.com:443"})
        ).assert_ok()
        (
            await http_client.post("/contact", headers={"Origin": "http://example.com/evil"})
        ).assert_forbidden().assert_header("x-karu-reason", "csrf-origin-mismatch")
        (await http_client.post("/contact", headers={"Origin": "http://["})).assert_forbidden()
        (await http_client.post("/contact", headers={"Sec-Fetch-Site": "none"})).assert_forbidden()


def test_allow_same_site_requires_origin_only() -> None:
    with pytest.raises(ValueError, match="origin_only=True"):
        ValidateCSRFToken(allow_same_site=True)
