"""Regression tests for SEC-01, SEC-02, SEC-05, SEC-07, SEC-11, SEC-13, and SEC-14."""

from __future__ import annotations

import io
import logging
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from starlette.datastructures import UploadFile

from karu import App, Options, Routes
from karu._internal.errors import StartupError
from karu.config import Env, from_env, read_testing_env
from karu.config.env import TESTING_DEFAULT_APP_KEY
from karu.cookie import Cookie
from karu.crypt import Encrypter, generate_key
from karu.log.scrubber import REDACTED, scrub_value
from karu.middleware import SecurityHeaders
from karu.routing import Router
from karu.storage import MemoryDisk, mount_storage_routes
from karu.testing import TestClient
from karu.validation import FileRule
from karu.validation.rule import ValidationContext
from karu.web import Request, Response, json_response
from karu.web import text as text_response
from karu.web._ws_origin import allowed_ws_origins, ws_origin_allowed

# ---------------------------------------------------------------------------
# SEC-01: TRUSTED_PROXIES defaults to () (fail-closed)
# ---------------------------------------------------------------------------


async def test_sec01_trusted_proxies_defaults_fail_closed() -> None:
    cfg = from_env(Env({}))
    assert cfg.server.trusted_proxies == ()

    def web(r: Router) -> None:
        async def whoami(req: Request) -> Response:
            return json_response({"ip": req.ip, "is_secure": req.is_secure, "host": req.host})

        r.get("/whoami", whoami)

    async with TestClient(Options(routes=Routes(web=web))) as client:
        resp = await client.get(
            "/whoami",
            headers={
                "X-Forwarded-For": "203.0.113.55",
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "evil.example",
            },
        )
        resp.assert_ok()
        data = resp.json()
        assert data["ip"] != "203.0.113.55"
        assert data["is_secure"] is False
        assert data["host"] != "evil.example"


# ---------------------------------------------------------------------------
# SEC-02: Signed storage URLs bound to url_prefix (no cross-disk replay)
# ---------------------------------------------------------------------------


async def test_sec02_signed_storage_url_blocks_cross_disk_replay() -> None:
    enc = Encrypter(generate_key())
    pub_disk = MemoryDisk(public=False, url_prefix="/storage/public", encrypter=enc)
    priv_disk = MemoryDisk(public=False, url_prefix="/storage/private", encrypter=enc)
    await pub_disk.put("secret.txt", b"public-data")
    await priv_disk.put("secret.txt", b"private-vault-data")

    def web(r: Router) -> None:
        mount_storage_routes(r, pub_disk, prefix="/storage/public")
        mount_storage_routes(r, priv_disk, prefix="/storage/private")

    async with TestClient(Options(routes=Routes(web=web))) as client:
        # Signed GET for /storage/public works on public, 403 on private.
        signed_get = pub_disk.temporary_url("secret.txt", timedelta(minutes=5))
        query = urlsplit(signed_get.url).query
        (await client.get(f"/storage/public/secret.txt?{query}")).assert_ok()
        (await client.get(f"/storage/private/secret.txt?{query}")).assert_status(403)

        # Signed PUT for /storage/public works on public, 403 on private.
        signed_put = pub_disk.temporary_upload_url(
            "upload.txt", timedelta(minutes=5), content_type="text/plain"
        )
        put_query = urlsplit(signed_put.url).query
        (
            await client.put(
                f"/storage/public/upload.txt?{put_query}",
                content=b"ok",
                headers={"Content-Type": "text/plain"},
            )
        ).assert_status(204)
        (
            await client.put(
                f"/storage/private/upload.txt?{put_query}",
                content=b"pwned",
                headers={"Content-Type": "text/plain"},
            )
        ).assert_status(403)
        assert not await priv_disk.exists("upload.txt")


# ---------------------------------------------------------------------------
# SEC-05: Production rejects hardcoded testing APP_KEY and warns on APP_DEBUG
# ---------------------------------------------------------------------------


def test_sec05_production_rejects_testing_app_key_and_warns_debug() -> None:
    testing_key = TESTING_DEFAULT_APP_KEY
    with pytest.raises(StartupError, match="default testing APP_KEY"):
        App(Options(env=Env({"APP_ENV": "production", "APP_KEY": testing_key})))

    with pytest.raises(StartupError, match="default testing APP_KEY"):
        App(
            Options(
                env=Env(
                    {
                        "APP_ENV": "prod",
                        "APP_KEY": generate_key(),
                        "APP_PREVIOUS_KEYS": testing_key,
                    }
                )
            )
        )

    warnings: list[tuple[str, dict[str, Any]]] = []

    class _FakeLogger:
        def warning(self, event: str, **kw: Any) -> None:
            warnings.append((event, kw))

        def bind(self, **_kw: Any) -> _FakeLogger:
            return self

    App(
        Options(
            env=Env({"APP_ENV": "production", "APP_DEBUG": "true", "APP_KEY": generate_key()}),
            logger=_FakeLogger(),
        )
    )
    assert any(ev == "app.debug_in_production" for ev, _ in warnings)


# ---------------------------------------------------------------------------
# SEC-07: CORS_ALLOWED_ORIGINS=* does not disable WS Origin validation
# ---------------------------------------------------------------------------


def test_sec07_cors_wildcard_does_not_allow_cross_origin_ws() -> None:
    app = App(
        Options(
            env=read_testing_env(
                {
                    "APP_URL": "https://app.example.com",
                    "CORS_ALLOWED_ORIGINS": "*",
                }
            )
        )
    )
    assert "*" not in allowed_ws_origins(app)
    assert ws_origin_allowed(app, "https://app.example.com", "app.example.com", is_secure=True)
    assert not ws_origin_allowed(app, "https://evil.example", "app.example.com", is_secure=True)

    # Explicit broadcast.allowed_origins=("*",) is still honored when opted in.
    from dataclasses import replace

    app_ws_wild = App(
        Options(
            env=read_testing_env({"APP_URL": "https://app.example.com"}),
            configure=lambda cfg, _: replace(
                cfg, broadcast=replace(cfg.broadcast, allowed_origins=("*",))
            ),
        )
    )
    assert ws_origin_allowed(app_ws_wild, "https://evil.example", "app.example.com", is_secure=True)


# ---------------------------------------------------------------------------
# SEC-11: FileRule empty-filename extension bypass & bounded read
# ---------------------------------------------------------------------------


async def test_sec11_file_rule_empty_filename_and_bounded_read() -> None:
    ctx = ValidationContext(field_path="avatar", data={})
    rule = FileRule(extensions=("png", "jpg"), max_bytes=1024)

    # Non-empty upload with empty filename MUST fail extension check.
    nameless = UploadFile(file=io.BytesIO(b"hello world"), filename="")
    errors = await rule.check(nameless, ctx)
    assert errors and "extension" in errors[0]

    # Bounded read: never reads more than max(max_bytes + 1, SNIFF_BYTES) for huge upload.
    reads: list[int | None] = []

    class _SpyUpload:
        filename = "big.png"
        size = 50 * 1024 * 1024

        async def read(self, n: int = -1) -> bytes:
            reads.append(n)
            return b"\x89PNG\r\n\x1a\n" + b"0" * (min(n, 4096) if n > 0 else 4096)

        async def seek(self, offset: int) -> None:
            del offset

    big_errors = await rule.check(_SpyUpload(), ctx)
    assert any("must not exceed 1 KB" in e for e in big_errors)
    assert reads and reads[0] is not None and reads[0] <= 65536

    # Understated/missing size: reads at most max(max_bytes + 1, SNIFF_BYTES) and catches overflow.
    no_size_reads: list[int | None] = []

    class _NoSizeUpload:
        filename = "exact.png"
        size = None

        def __init__(self, payload: bytes) -> None:
            self._payload = payload

        async def read(self, n: int = -1) -> bytes:
            no_size_reads.append(n)
            return self._payload if n < 0 else self._payload[:n]

        async def seek(self, offset: int) -> None:
            del offset

    exact_ok = await rule.check(_NoSizeUpload(b"x" * 1024), ctx)
    assert exact_ok == []
    assert no_size_reads[-1] == 65536  # max(1024 + 1, SNIFF_BYTES)

    over_by_one = await rule.check(_NoSizeUpload(b"x" * 1025), ctx)
    assert any("must not exceed 1 KB" in e for e in over_by_one)


async def test_sec05_production_warnings_support_stdlib_logger(
    caplog: pytest.LogCaptureFixture,
) -> None:
    stdlib_logger = logging.getLogger("test.karu.stdlib_prod")
    with caplog.at_level(logging.WARNING, logger="test.karu.stdlib_prod"):
        app = App(
            Options(
                env=Env(
                    {
                        "APP_ENV": "production",
                        "APP_DEBUG": "true",
                        "APP_KEY": generate_key(),
                        "TRUSTED_PROXIES": "*",
                    }
                ),
                logger=stdlib_logger,
            )
        )
        from karu._boot_lifecycle import warn_wildcard_proxies

        warn_wildcard_proxies(app)
    messages = [r.getMessage() for r in caplog.records]
    assert any("app.debug_in_production" in m for m in messages)
    assert any("security.trusted_proxies_wildcard" in m for m in messages)


# ---------------------------------------------------------------------------
# SEC-13: URL userinfo scrubbing in logs and debug error pages
# ---------------------------------------------------------------------------


async def test_sec13_url_userinfo_scrubbed_in_logs_and_debug_errors() -> None:
    pg_dsn = "postgresql+asyncpg://admin:SuperSecret99@db.internal:5432/prod"
    redis_dsn = "redis://:RedisPass42@127.0.0.1:6379/0"
    assert scrub_value(pg_dsn) == f"postgresql+asyncpg://admin:{REDACTED}@db.internal:5432/prod"
    assert scrub_value(redis_dsn) == f"redis://:{REDACTED}@127.0.0.1:6379/0"
    # Non-credential URLs remain intact.
    assert scrub_value("https://example.com:8443/user@domain") == (
        "https://example.com:8443/user@domain"
    )

    def web(r: Router) -> None:
        async def boom(_req: Request) -> Response:
            raise RuntimeError(f"Failed connecting to {pg_dsn} with Bearer topsecret123")

        r.get("/boom", boom)

    async with TestClient(
        Options(env=read_testing_env({"APP_DEBUG": "true"}), routes=Routes(web=web))
    ) as client:
        html_resp = await client.get("/boom", headers={"Accept": "text/html"})
        html_resp.assert_status(500)
        assert "SuperSecret99" not in html_resp.text
        assert "topsecret123" not in html_resp.text
        assert REDACTED in html_resp.text

        json_resp = await client.get("/boom", headers={"Accept": "application/json"})
        json_resp.assert_status(500)
        assert "SuperSecret99" not in json_resp.text
        assert "topsecret123" not in json_resp.text


# ---------------------------------------------------------------------------
# SEC-14: SecurityHeaders default Referrer-Policy + HSTS, Cookie SameSite=None
# ---------------------------------------------------------------------------


async def test_sec14_security_headers_hsts_and_cookie_samesite_none(tmp_path: Path) -> None:
    del tmp_path
    with pytest.raises(ValueError, match="secure=True"):
        Cookie("sid", "val", samesite="none", secure=False)
    ok_cookie = Cookie("sid", "val", samesite="none", secure=True)
    assert ok_cookie.secure is True

    def web(r: Router) -> None:
        async def ok(_req: Request) -> Response:
            return text_response("ok")

        r.middleware(SecurityHeaders(hsts="max-age=31536000; includeSubDomains")).get("/hsts", ok)
        r.middleware(SecurityHeaders(referrer_policy=None)).get("/no-ref", ok)

    def remove_global_sec_headers(stacks: Any, _cfg: Any) -> None:
        stacks.global_.remove(SecurityHeaders)

    async with TestClient(
        Options(
            env=read_testing_env({"TRUSTED_PROXIES": "*"}),
            routes=Routes(web=web),
            middleware=remove_global_sec_headers,
        )
    ) as client:
        http_resp = await client.get("/hsts")
        http_resp.assert_ok()
        assert http_resp.headers["referrer-policy"] == "strict-origin-when-cross-origin"
        assert "strict-transport-security" not in http_resp.headers

        https_resp = await client.get("/hsts", headers={"X-Forwarded-Proto": "https"})
        https_resp.assert_ok()
        assert https_resp.headers["strict-transport-security"] == (
            "max-age=31536000; includeSubDomains"
        )

        no_ref = await client.get("/no-ref")
        no_ref.assert_ok()
        assert "referrer-policy" not in no_ref.headers
