"""Regression tests for DX-001..005, DX-011, DX-015(3), DX-017, DX-020..023, DX-026."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from markupsafe import Markup
from rich.console import Console as RichConsole

from karu import Options, Routes
from karu.config import read_testing_env
from karu.console import Console, ConsoleContext, ServeCommand, parse_params
from karu.console.builtin import default_commands
from karu.crypt import generate_key
from karu.routing import Router
from karu.scaffold import scaffold_app
from karu.testing import TestClient
from karu.vite import Vite, build_asset_handler


def _make_runner() -> tuple[Console, io.StringIO]:
    buf = io.StringIO()
    rich_con = RichConsole(file=buf, force_terminal=False, no_color=True)
    return Console(console=rich_con, defaults=default_commands()), buf


class _ExplodingServe:
    name = "serve"
    description = "Run the HTTP application with Uvicorn."
    params = ServeCommand.params

    def __init__(self) -> None:
        self.called = False

    async def handle(self, c: ConsoleContext) -> int:
        del c
        self.called = True
        raise AssertionError("serve.handle() must never run when --help/-h is passed")


async def test_serve_help_flags_do_not_execute_command() -> None:
    runner, buf = _make_runner()
    spy = _ExplodingServe()
    runner.register(spy)

    for flag in ("--help", "-h"):
        buf.seek(0)
        buf.truncate(0)
        code = await runner.arun(["serve", flag])
        assert code == 0
        out = buf.getvalue()
        assert "serve" in out
        assert "--host" in out
        assert "--port" in out
        assert spy.called is False

    buf.seek(0)
    buf.truncate(0)
    assert await runner.arun(["--help"]) == 0
    assert "Available Commands" in buf.getvalue()

    assert await runner.arun(["does-not-exist", "--help"]) == 1


async def test_help_serve_shows_usage_and_serve_prints_banner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner, buf = _make_runner()
    assert await runner.arun(["help", "serve"]) == 0
    out = buf.getvalue()
    assert "Usage: serve [OPTIONS]" in out and "--host" in out and "--port" in out

    served: list[tuple[str, int]] = []

    class _FakeServer:
        def __init__(
            self, cfg: uvicorn.Config, *, on_exit: Any = None, on_listening: Any = None
        ) -> None:
            self._cfg = cfg
            self._on_listening = on_listening

        async def serve(self) -> None:
            served.append((self._cfg.host, self._cfg.port))
            self._on_listening(self._cfg.port)

    monkeypatch.setattr("karu.console.builtin.GracefulServer", _FakeServer)

    opts = Options(env=read_testing_env({"APP_NAME": "BannerApp", "APP_KEY": generate_key()}))
    async with TestClient(opts) as client:
        cmd_buf = io.StringIO()
        ctx = ConsoleContext(
            app=client.app,
            console=RichConsole(file=cmd_buf, force_terminal=False, no_color=True),
            params=parse_params(ServeCommand(), ("--host=127.0.0.1", "--port=9123")),
        )
        assert await ServeCommand().handle(ctx) == 0
        assert "Listening on http://localhost:9123" in cmd_buf.getvalue()

        v6_buf = io.StringIO()
        v6_ctx = ConsoleContext(
            app=client.app,
            console=RichConsole(file=v6_buf, force_terminal=False, no_color=True),
            params=parse_params(ServeCommand(), ("--host=::1", "--port=9124")),
        )
        assert await ServeCommand().handle(v6_ctx) == 0
        assert "Listening on http://[::1]:9124" in v6_buf.getvalue()

    assert served == [("127.0.0.1", 9123), ("::1", 9124)]


async def test_build_asset_handler_serves_and_blocks_escapes(tmp_path: Path) -> None:
    public_dir = tmp_path / "public"
    build_dir = public_dir / "build" / "assets"
    build_dir.mkdir(parents=True)
    (build_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")
    (build_dir / "app.css").write_text("body { color: #000; }", encoding="utf-8")
    (build_dir / "icon.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"></svg>', encoding="utf-8"
    )
    outside = tmp_path / "secret.js"
    outside.write_text("SECRET", encoding="utf-8")
    (build_dir / "escape.js").symlink_to(outside)

    handler = build_asset_handler(public_dir)

    def web(router: Router, cfg: Any) -> None:
        del cfg
        router.get("/build/{path:path}", handler).name("build.asset")

    opts = Options(
        env=read_testing_env({"APP_NAME": "ViteTest", "APP_KEY": generate_key()}),
        routes=Routes(web=web),
    )
    async with TestClient(opts) as client:
        js = await client.get("/build/assets/app.js")
        js.assert_ok()
        assert "javascript" in js.headers.get("content-type", "")
        assert js.headers.get("cache-control") == "public, max-age=31536000, immutable"
        assert js.headers.get("x-content-type-options") == "nosniff"
        assert "content-security-policy" not in js.headers

        css = await client.get("/build/assets/app.css")
        css.assert_ok()
        assert "text/css" in css.headers.get("content-type", "")

        svg = await client.get("/build/assets/icon.svg")
        svg.assert_ok()
        assert svg.headers.get("content-security-policy") == "sandbox; default-src 'none'"

        for bad in (
            "/build/../secret.js",
            "/build/assets/escape.js",
            "/build/assets/missing.js",
            "/build/assets\\app.js",
        ):
            (await client.get(bad)).assert_status(404)
        (await client.get("/build/assets/app.js%00.png")).assert_status(400)


def test_vite_returns_empty_markup_when_unbuilt_in_local_and_testing(
    tmp_path: Path,
) -> None:
    for env_name in ("local", "testing"):
        vite = Vite(tmp_path, app_env=env_name)
        assert vite.is_hmr() is False
        assert vite.react_refresh() == Markup("")
        assert vite.tags("resources/js/app.tsx") == Markup("")

    prod_vite = Vite(tmp_path, app_env="production")
    with pytest.raises(FileNotFoundError):
        prod_vite.tags("resources/js/app.tsx")


def test_scaffold_template_fixes(tmp_path: Path) -> None:
    target = scaffold_app("my_demo", dest_dir=tmp_path)

    pyproject = (target / "pyproject.toml").read_text(encoding="utf-8")
    assert 'dependencies = ["karu[sqlite,schedule]"]' in pyproject
    assert 'asyncio_mode = "auto"' in pyproject
    assert 'pythonpath = ["."]' in pyproject

    pkg_json = json.loads((target / "package.json").read_text(encoding="utf-8"))
    assert pkg_json["name"] == "my-demo"
    assert "{{app_" not in json.dumps(pkg_json)

    vite_cfg = (target / "vite.config.ts").read_text(encoding="utf-8")
    assert "publicDir: false" in vite_cfg
    for sig in ("SIGHUP", "SIGINT", "SIGTERM", "SIGQUIT"):
        assert sig in vite_cfg

    app_html = (target / "resources" / "views" / "app.html").read_text(encoding="utf-8")
    assert "has_assets" not in app_html
    assert "{{ pwa_head() }}" in app_html  # it writes the icons

    web_py = (target / "app" / "routes" / "web.py").read_text(encoding="utf-8")
    assert "build_asset_handler" in web_py

    env_example = (target / ".env.example").read_text(encoding="utf-8")
    for key in (
        "# DB_URL=",
        "# CACHE_DRIVER=",
        "# QUEUE_DRIVER=",
        "# SESSION_DRIVER=",
        "# MAIL_MAILER=",
        "# STORAGE_LOCAL_ROOT=",
        "# STORAGE_PUBLIC_ROOT=",
    ):
        assert key in env_example

    readme = (target / "README.md").read_text(encoding="utf-8")
    for cmd in ("main.py serve", "main.py migrate", "pytest", "pnpm run build"):
        assert cmd in readme

    feature_test = (target / "tests" / "feature" / "test_ping.py").read_text(encoding="utf-8")
    assert "TestClient" in feature_test
    assert "/api/ping" in feature_test
