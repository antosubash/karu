"""Tests for trusted forwarded headers, Vite ASSET_URL, and RFC 6750 401 scope challenges."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from starlette.datastructures import MutableHeaders

from karu import App, Options, Routes
from karu._internal.errors import StartupError
from karu.auth import RequireTokenScopes, via
from karu.config import Env
from karu.routing import Router
from karu.testing import TestClient
from karu.vite import Vite
from karu.web import Request, Response, json_response, parse_proxies


def test_trusted_headers_filters_unlisted_forwarded_headers() -> None:
    proxies = parse_proxies("10.0.0.0/8").with_headers("X-Forwarded-For", "X-Forwarded-Proto")
    headers = MutableHeaders(
        {
            "host": "app.example.com",
            "x-forwarded-for": "203.0.113.5",
            "x-forwarded-proto": "https",
            "x-forwarded-host": "evil.example.com",
            "x-forwarded-port": "9999",
        }
    )
    ip, is_secure, host = proxies.apply("10.1.2.3", "http", headers)
    assert ip == "203.0.113.5"
    assert is_secure is True
    assert host == "app.example.com"
    assert "x-forwarded-host" not in headers
    assert "x-forwarded-port" not in headers


def test_invalid_trusted_header_fails_fast_at_boot() -> None:
    with pytest.raises(ValueError, match="Unsupported trusted forwarded header"):
        parse_proxies("10.0.0.0/8").with_headers("X-Forwarded-Bogus")

    with pytest.raises(StartupError, match="Unsupported trusted forwarded header"):
        App(
            Options(
                env=Env(
                    {
                        "TRUSTED_PROXIES": "10.0.0.0/8",
                        "TRUSTED_HEADERS": "X-Forwarded-For,X-Forwarded-Bogus",
                    }
                )
            )
        )


def test_vite_serves_built_assets_from_asset_url_and_prefers_hmr(tmp_path: Path) -> None:
    build_dir = tmp_path / "build"
    build_dir.mkdir()
    (build_dir / "manifest.json").write_text(
        json.dumps(
            {
                "resources/js/app.tsx": {
                    "file": "assets/app.js",
                    "css": ["assets/app.css"],
                    "imports": ["_chunk.js"],
                    "isEntry": True,
                },
                "_chunk.js": {"file": "assets/chunk.js"},
            }
        ),
        encoding="utf-8",
    )

    vite = Vite(tmp_path, app_env="production", asset_url="https://cdn.example.com/")
    tags = str(vite.tags("resources/js/app.tsx"))
    assert "https://cdn.example.com/build/assets/app.js" in tags
    assert "https://cdn.example.com/build/assets/app.css" in tags
    assert "https://cdn.example.com/build/assets/chunk.js" in tags

    # Local HMR dev server still takes precedence over ASSET_URL.
    (tmp_path / "hot").write_text("http://127.0.0.1:5173", encoding="utf-8")
    local_vite = Vite(tmp_path, app_env="local", asset_url="https://cdn.example.com")
    local_tags = str(local_vite.tags("resources/js/app.tsx"))
    assert "http://127.0.0.1:5173" in local_tags
    assert "cdn.example.com" not in local_tags


def test_invalid_asset_url_fails_fast_at_boot() -> None:
    with pytest.raises(StartupError, match="ASSET_URL"):
        App(Options(env=Env({"ASSET_URL": "javascript:alert(1)"})))


@pytest.mark.asyncio
async def test_require_token_scopes_includes_rfc6750_scope_on_401_bare_route() -> None:
    async def _no_token(req: Request) -> None:
        return None

    def bare_routes(r: Router) -> None:
        async def mcp(req: Request) -> Response:
            return json_response({"ok": True})

        r.get("/mcp", mcp).middleware(
            via(_no_token).optional(),
            RequireTokenScopes("orders:read", "orders:write"),
        )

    opts = Options(routes=Routes(bare=bare_routes))
    async with TestClient(opts) as client:
        resp = (await client.get("/mcp")).assert_unauthorized()
        resp.assert_header("www-authenticate", 'Bearer scope="orders:read orders:write"')

        bad = (
            await client.get("/mcp", headers={"authorization": "Bearer invalid-token"})
        ).assert_unauthorized()
        bad.assert_header(
            "www-authenticate",
            'Bearer error="invalid_token", scope="orders:read orders:write"',
        )
