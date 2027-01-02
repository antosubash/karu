"""Unit and integration tests for framework-level verification (``karu.verify``)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import Options, Routes, VerifyConfig, orm
from karu.auth import (
    Authenticate,
    ModelUsers,
    RedirectIfAuthenticated,
    RequireVerifiedEmail,
    via,
)
from karu.config import Config
from karu.dates import now as karu_now
from karu.migrate import Migration
from karu.routing import Router
from karu.schema import Blueprint, Schema
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken
from karu.testing import TestClient
from karu.verify import VerifyReport, assert_verified, verify_app
from karu.web import Request, Response, html, json_response, redirect_route


class _VerifyBase(orm.Model, DeclarativeBase):
    pass


class _VerifyUser(_VerifyBase):
    __tablename__ = "verify_users"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True, init=False)
    name: Mapped[str] = mapped_column(default="")
    email: Mapped[str] = mapped_column(unique=True)
    password: Mapped[str] = mapped_column(default="")
    remember_token_hash: Mapped[str | None] = mapped_column(default=None)
    email_verified_at: Mapped[datetime | None] = mapped_column(default=None)

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.remember_token_hash

    def set_remember_token(self, token: str | None) -> None:
        self.remember_token_hash = token

    def auth_email(self) -> str:
        return self.email

    def has_verified_email(self) -> bool:
        return self.email_verified_at is not None

    def mark_email_as_verified(self) -> None:
        self.email_verified_at = karu_now()


async def _create_verify_users_table(schema: Schema) -> None:
    def _define(t: Blueprint) -> None:
        t.id()
        t.string("name")
        t.string("email").unique()
        t.string("password")
        t.string("remember_token_hash").nullable()
        t.timestamp("email_verified_at").nullable()

    await schema.create("verify_users", _define)


_USER_MIGRATIONS = (Migration("m20260101000000_create_verify_users", _create_verify_users_table),)


async def _ok_page(request: Request) -> Response:
    del request
    return html(
        '<html><body><a href="/about">About</a><script>const x = "{{ok}}";</script></body></html>'
    )


async def _about_page(request: Request) -> Response:
    del request
    return html("<html><body><h1>About</h1></body></html>")


async def _ok_api(request: Request) -> Response:
    del request
    return json_response({"status": "ok"})


async def _ok_submit(request: Request) -> Response:
    del request
    return json_response({"saved": True})


@pytest.mark.asyncio
async def test_clean_app_passes_verify_and_manifest() -> None:
    def web_routes(router: Router, cfg: Config) -> None:
        del cfg
        mw = (EncryptCookies(), StartSession(), ValidateCSRFToken())
        router.middleware(*mw).group(
            lambda r: (
                r.get("/", _ok_page).name("home"),
                r.get("/about", _about_page).name("about"),
                r.post("/submit", _ok_submit).name("submit"),
            )
        )

    def api_routes(router: Router, cfg: Config) -> None:
        del cfg
        router.get("/ping", _ok_api).name("api.ping")

    opts = Options(routes=Routes(web=web_routes, api=api_routes, api_prefix="/api"))
    report = await assert_verified(opts, check_structure=False, strict=True)

    assert report.ok
    assert report.checks_run >= 5
    data = report.to_dict()
    assert data["ok"] is True
    assert data["error_count"] == 0
    assert data["warning_count"] == 0
    assert data["manifest"]["app_route_count"] == 4
    manifest_text = report.format_manifest()
    assert "Capability Manifest:" in manifest_text
    assert "/about" in manifest_text
    assert "[csrf]" in manifest_text


@pytest.mark.asyncio
async def test_detects_missing_csrf_template_leak_broken_links_and_500s(tmp_path: Path) -> None:
    async def buggy_param(request: Request) -> Response:
        return json_response({"id": int(request.path_value("item_id"))})

    async def buggy_post(request: Request) -> Response:
        body = await request.json()
        return json_response({"title": body["title"].upper()})

    async def buggy_html(request: Request) -> Response:
        del request
        return html(
            '<html><body><a href="/does-not-exist">Missing</a>'
            '<img src="/missing.png"><p>{{ leaked_var }}</p></body></html>'
        )

    async def buggy_redirect(request: Request) -> Response:
        del request
        return redirect_route("never.registered")

    (tmp_path / "app" / "handlers").mkdir(parents=True)
    (tmp_path / "app" / "handlers" / "billing.py").write_text(
        'from karu.web import redirect_route\ndef go(): return redirect_route("invoices.show")\n',
        encoding="utf-8",
    )
    (tmp_path / "resources" / "views").mkdir(parents=True)
    (tmp_path / "resources" / "views" / "nav.html").write_text(
        "<a href=\"{{ route('reports.export') }}\">Export</a>\n",
        encoding="utf-8",
    )

    def web_routes(router: Router, cfg: Config) -> None:
        del cfg
        router.post("/no-csrf", _ok_submit).name("no.csrf")
        router.get("/broken", buggy_html).name("broken")
        router.get("/go", buggy_redirect).name("go")

    def api_routes(router: Router, cfg: Config) -> None:
        del cfg
        router.get("/items/{item_id}", buggy_param).name("api.items.show")
        router.post("/widgets", buggy_post).name("api.widgets.store")

    opts = Options(routes=Routes(web=web_routes, api=api_routes, api_prefix="/api"))
    report = await verify_app(opts, app_root=tmp_path, check_structure=False)

    assert not report.ok
    categories = {f.category for f in report.errors}
    assert "missing-csrf" in categories
    assert "missing-route-ref" in categories
    assert "template-leak" in categories
    assert "broken-link-or-asset" in categories
    assert "param-boundary-500" in categories
    assert "empty-payload-500" in categories
    assert "server-error" in categories

    with pytest.raises(AssertionError, match=r"\[FAIL\]"):
        await assert_verified(opts, app_root=tmp_path, check_structure=False)


@pytest.mark.asyncio
async def test_auth_verified_guest_only_and_optional_via_guard() -> None:
    async def optional_resolver(request: Request) -> Any:
        del request
        return None

    async def authed_page(request: Request) -> Response:
        del request
        return html('<html><body><a href="/missing-behind-auth">Broken</a></body></html>')

    def web_routes(router: Router, cfg: Config) -> None:
        del cfg
        base = (EncryptCookies(), StartSession(), ValidateCSRFToken())
        router.middleware(*base, via(optional_resolver).optional()).group(
            lambda r: r.get("/setup", _about_page).name("setup")
        )
        router.middleware(*base, RedirectIfAuthenticated()).group(
            lambda r: r.get("/login", _about_page).name("login")
        )
        router.middleware(*base, Authenticate(), RequireVerifiedEmail()).group(
            lambda r: r.get("/dashboard", authed_page).name("dashboard")
        )

    opts = Options(
        routes=Routes(web=web_routes),
        migrations=_USER_MIGRATIONS,
        users=ModelUsers(_VerifyUser, remember_token_col="remember_token_hash"),
    )
    report = await verify_app(opts, check_structure=False)

    assert "verified_user" in report.seeded_actors
    assert "unverified_user" in report.seeded_actors
    # Optional ViaGuard on /setup must NOT trigger auth-bypass
    assert all(f.category != "auth-bypass" for f in report.findings)
    assert all(f.category != "unverified-bypass" for f in report.findings)
    assert all(f.category != "guest-only-bypass" for f in report.findings)
    # Authenticated crawl catches broken link *behind* login!
    broken = [f for f in report.errors if f.category == "broken-link-or-asset"]
    assert len(broken) == 1
    assert "/missing-behind-auth" in broken[0].target


@pytest.mark.asyncio
async def test_exemptions_and_stale_exemption_warnings() -> None:
    def web_routes(router: Router, cfg: Config) -> None:
        del cfg
        router.post("/webhook", _ok_submit).name("webhook")

    cfg = VerifyConfig(
        exempt_checks=(
            ("missing-csrf", "POST /webhook"),
            ("missing-csrf", "POST /never-existed"),
        ),
        check_structure=False,
    )
    opts = Options(routes=Routes(web=web_routes), verify=cfg)
    report = await verify_app(opts)

    assert report.ok
    assert len(report.warnings) == 1
    assert report.warnings[0].category == "stale-exemption"
    assert not report.passed(strict=True)


@pytest.mark.asyncio
async def test_custom_verify_scenario_runs_and_reports_errors() -> None:
    @dataclass
    class _FailingScenario:
        name: str = "check-ping"

        async def run(self, client: TestClient, report: VerifyReport) -> None:
            resp = await client.get("/api/ping")
            if resp.status_code == 200:
                report.add("error", "scenario-check", "/api/ping", "Synthetic scenario failure.")

    def api_routes(router: Router, cfg: Config) -> None:
        del cfg
        router.get("/ping", _ok_api).name("api.ping")

    opts = Options(
        routes=Routes(api=api_routes, api_prefix="/api"),
        verify=VerifyConfig(scenarios=(_FailingScenario(),), check_structure=False),
    )
    report = await verify_app(opts)
    assert not report.ok
    assert any(f.category == "scenario-check" for f in report.errors)


@pytest.mark.asyncio
async def test_verify_cli_command_flags() -> None:
    def api_routes(router: Router, cfg: Config) -> None:
        del cfg
        router.get("/ping", _ok_api).name("api.ping")

    opts = Options(
        routes=Routes(api=api_routes, api_prefix="/api"),
        verify=VerifyConfig(check_structure=False),
    )
    async with TestClient(opts) as client:
        res_ok = await client.command().run("verify", "--manifest")
        assert res_ok.exit_code == 0
        assert "[PASS]" in res_ok.output
        assert "Capability Manifest:" in res_ok.output

        res_json = await client.command().run("verify", "--json")
        assert res_json.exit_code == 0
        payload = json.loads(res_json.output)
        assert payload["ok"] is True
        assert payload["error_count"] == 0


@pytest.mark.asyncio
async def test_review_regressions_internal_prefix_csrf_except_protocol_relative_and_rotation() -> (
    None
):
    async def page_with_protocol_relative(request: Request) -> Response:
        del request
        return html(
            '<html><body><script src="//cdn.example.com/lib.js"></script>'
            '<a href="//example.com/docs">Docs</a></body></html>'
        )

    async def rotate_session(request: Request) -> Response:
        if request.session is not None:
            request.session.regenerate(destroy_old=True)
        return json_response({"rotated": True})

    async def buggy_after_rotate(request: Request) -> Response:
        body = await request.json()
        return json_response({"val": body["required_key"]})

    class _DemoCommand:
        name = "demo:hello"
        description = "Demo command."

        async def handle(self, c: Any) -> int:
            del c
            return 0

    def web_routes(router: Router, cfg: Config) -> None:
        del cfg
        # /uploads starts with /up — must NOT be skipped as internal!
        router.post("/uploads", _ok_submit).name("uploads.store")
        mw = (
            EncryptCookies(),
            StartSession(),
            ValidateCSRFToken(except_=("webhooks/*",)),
        )
        router.middleware(*mw).group(
            lambda r: (
                r.get("/", page_with_protocol_relative).name("home"),
                r.post("/webhooks/stripe", _ok_submit).name("webhooks.stripe"),
                r.post("/rotate", rotate_session).name("rotate"),
                r.post("/after-rotate", buggy_after_rotate).name("after.rotate"),
            )
        )

    opts = Options(
        routes=Routes(web=web_routes),
        commands=(_DemoCommand(),),
    )
    report = await verify_app(opts, check_structure=False)

    # 1. /uploads was NOT skipped as internal -> missing-csrf caught
    assert any(f.category == "missing-csrf" and f.target == "POST /uploads" for f in report.errors)
    # 2. ValidateCSRFToken(except_=("webhooks/*",)) did NOT false-positive
    assert all(f.target != "POST /webhooks/stripe" for f in report.findings)
    # 3. Protocol-relative external URLs did NOT false-positive
    assert all(f.category != "broken-link-or-asset" for f in report.findings)
    # 4. CSRF token refreshed after /rotate -> /after-rotate empty-payload-500 caught!
    assert any(
        f.category == "empty-payload-500" and f.target == "POST /after-rotate"
        for f in report.errors
    )
    # 5. Registered app commands appear in report.commands and JSON manifest
    assert "demo:hello" in report.commands
    assert "demo:hello" in report.to_dict()["manifest"]["commands"]


@pytest.mark.asyncio
async def test_package_verify_scenarios_order_and_browser_paths() -> None:
    order: list[str] = []

    @dataclass
    class _PkgScenario:
        name: str = "pkg-scenario"

        async def run(self, client: TestClient, report: VerifyReport) -> None:
            del client
            order.append("package")
            report.add_browser_path("/items/42")
            report.add_browser_path("items/42")  # deduplicated

    @dataclass
    class _AppScenario:
        name: str = "app-scenario"

        async def run(self, client: TestClient, report: VerifyReport) -> None:
            del client
            order.append("app")
            report.add_browser_path("/items/99")

    class _DemoPackage:
        def register(self, registrar: Any) -> None:
            registrar.verify_scenarios(_PkgScenario())

    def api_routes(router: Router, cfg: Config) -> None:
        del cfg
        router.get("/ping", _ok_api).name("api.ping")

    opts = Options(
        packages=(_DemoPackage(),),
        routes=Routes(api=api_routes, api_prefix="/api"),
        verify=VerifyConfig(scenarios=(_AppScenario(),), check_structure=False),
    )
    report = await verify_app(opts)

    assert report.ok
    assert order == ["package", "app"]
    assert report.browser_paths == ["/items/42", "/items/99"]


@pytest.mark.asyncio
async def test_html_report_generation_escaping_and_cli_flag(tmp_path: Path) -> None:
    from karu.verify import PageSnapshot, render_html_report

    def web_routes(router: Router, cfg: Config) -> None:
        del cfg
        router.get("/", _ok_page).name("home")
        router.get("/about", _about_page).name("about")

    out_file = tmp_path / "verify" / "report.html"
    opts = Options(
        routes=Routes(web=web_routes),
        verify=VerifyConfig(check_structure=False),
    )
    async with TestClient(opts) as client:
        res = await client.command().run("verify", f"--report={out_file}")
        assert res.exit_code == 0
        assert f"Report: {out_file}" in res.output

    assert out_file.is_file()
    content = out_file.read_text(encoding="utf-8")
    assert "<!doctype html>" in content
    assert "Karu Verification Report" in content
    assert "/about" in content

    # Verify HTML escaping & embedded snapshot rendering
    snap_report = VerifyReport(
        snapshots=[
            PageSnapshot(
                path="/<script>alert(1)</script>",
                actor="guest",
                status=200,
                title="<b>Title</b>",
                desktop_png_b64="AA' onload='alert(1)",
                mobile_png_b64="BB' onload='alert(2)",
                desktop_overflow_px=12,
            )
        ]
    )
    rendered = render_html_report(snap_report, app_name="<App & Co>")
    assert "<script>alert(1)</script>" not in rendered
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered
    assert "&lt;App &amp; Co&gt;" in rendered
    assert "onload='alert(1)" not in rendered
    assert "data:image/png;base64,AA&#x27; onload=&#x27;alert(1)" in rendered
    assert "data:image/png;base64,BB&#x27; onload=&#x27;alert(2)" in rendered
    assert "desktop overflow 12px" in rendered


@pytest.mark.asyncio
async def test_browser_checks_report_missing_browser_gracefully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import karu.verify.browser as browser_mod

    async def _fail_launch(_pw: Any) -> Any:
        raise RuntimeError("Executable doesn't exist")

    monkeypatch.setattr(browser_mod, "_launch_chromium", _fail_launch)

    def web_routes(router: Router, cfg: Config) -> None:
        del cfg
        router.get("/", _ok_page).name("home")
        router.get("/about", _about_page).name("about")

    opts = Options(
        routes=Routes(web=web_routes),
        verify=VerifyConfig(check_structure=False),
    )
    report = await verify_app(opts, browser=True)
    assert not report.ok
    assert any(f.category == "browser-unavailable" for f in report.errors)


@pytest.mark.asyncio
async def test_browser_checks_isolate_per_page_errors(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import karu.verify.browser as browser_mod
    from karu.verify import PageSnapshot

    class _FakeBrowser:
        async def close(self) -> None:
            return None

    async def _fake_launch(_pw: Any) -> Any:
        return _FakeBrowser()

    async def _fake_capture(_browser: Any, _base_url: str, path: str, _report: VerifyReport) -> Any:
        if path == "/":
            raise TimeoutError("navigation timed out")
        return PageSnapshot(
            path=path,
            actor="guest",
            status=200,
            title="About",
            desktop_png_b64="AAAA",
            mobile_png_b64="BBBB",
        )

    monkeypatch.setattr(browser_mod, "_launch_chromium", _fake_launch)
    monkeypatch.setattr(browser_mod, "_capture_page", _fake_capture)

    def web_routes(router: Router, cfg: Config) -> None:
        del cfg
        router.get("/", _ok_page).name("home")
        router.get("/about", _about_page).name("about")

    out_file = tmp_path / "report.html"
    opts = Options(routes=Routes(web=web_routes), verify=VerifyConfig(check_structure=False))
    report = await verify_app(opts, browser=True, report_path=out_file)

    assert not report.ok
    assert any(f.category == "browser-error" and f.target == "GET /" for f in report.errors)
    assert [s.path for s in report.snapshots] == ["/about"]
    assert out_file.is_file()


@pytest.mark.asyncio
async def test_browser_capture_enforces_mobile_first_invariants() -> None:
    from karu.verify.browser import DESKTOP_VIEWPORT, MOBILE_VIEWPORT, _capture_page

    class _FakeResponse:
        status = 200

    class _FakePage:
        def __init__(
            self,
            *,
            is_mobile: bool,
            overflow: int,
            has_viewport: bool,
            mobile_console_err: str | None = None,
            mobile_broken_images: list[str] | None = None,
        ) -> None:
            self._is_mobile = is_mobile
            self._overflow = overflow
            self._has_viewport = has_viewport
            self._mobile_console_err = mobile_console_err
            self._mobile_broken_images = mobile_broken_images or []
            self._listeners: dict[str, list[Any]] = {}

        def on(self, event: str, fn: Any) -> None:
            self._listeners.setdefault(event, []).append(fn)

        async def goto(self, _url: str, **_kwargs: Any) -> _FakeResponse:
            if self._is_mobile and self._mobile_console_err is not None:

                class _Msg:
                    type = "error"
                    text = self._mobile_console_err

                for fn in self._listeners.get("console", ()):
                    fn(_Msg())
            return _FakeResponse()

        async def wait_for_load_state(self, _state: str, **_kwargs: Any) -> None:
            return None

        async def title(self) -> str:
            return "Demo"

        async def evaluate(self, script: str) -> Any:
            if "document.images" in script:
                return self._mobile_broken_images if self._is_mobile else []
            if 'meta[name="viewport"' in script:
                return self._has_viewport
            if "scrollWidth" in script:
                return self._overflow
            raise AssertionError(f"Unexpected evaluate script: {script}")

        async def screenshot(self, **_kwargs: Any) -> bytes:
            return b"png"

    class _FakeContext:
        def __init__(self, page: _FakePage) -> None:
            self._page = page

        async def new_page(self) -> _FakePage:
            return self._page

        async def close(self) -> None:
            return None

    class _FakeBrowser:
        def __init__(
            self,
            *,
            desktop_overflow: int = 0,
            mobile_overflow: int = 0,
            has_viewport: bool = True,
            mobile_console_err: str | None = None,
            mobile_broken_images: list[str] | None = None,
        ) -> None:
            self._desktop_overflow = desktop_overflow
            self._mobile_overflow = mobile_overflow
            self._has_viewport = has_viewport
            self._mobile_console_err = mobile_console_err
            self._mobile_broken_images = mobile_broken_images or []

        async def new_context(self, *, viewport: dict[str, int]) -> _FakeContext:
            if viewport == DESKTOP_VIEWPORT:
                return _FakeContext(
                    _FakePage(
                        is_mobile=False,
                        overflow=self._desktop_overflow,
                        has_viewport=self._has_viewport,
                    )
                )
            assert viewport == MOBILE_VIEWPORT
            return _FakeContext(
                _FakePage(
                    is_mobile=True,
                    overflow=self._mobile_overflow,
                    has_viewport=self._has_viewport,
                    mobile_console_err=self._mobile_console_err,
                    mobile_broken_images=self._mobile_broken_images,
                )
            )

    # Failing case: missing viewport meta, mobile horizontal overflow, mobile console + image error
    bad_report = VerifyReport()
    await _capture_page(
        _FakeBrowser(
            desktop_overflow=0,
            mobile_overflow=48,
            has_viewport=False,
            mobile_console_err="mobile boom",
            mobile_broken_images=["/img/mobile-hero.png"],
        ),
        "http://127.0.0.1:8000",
        "/dashboard",
        bad_report,
    )
    assert not bad_report.ok
    error_categories = {f.category for f in bad_report.errors}
    assert "browser-missing-viewport" in error_categories
    assert "browser-horizontal-overflow" in error_categories
    assert "browser-console-error" in error_categories
    assert "browser-broken-image" in error_categories

    # Passing case: responsive viewport, zero mobile overflow, no errors
    good_report = VerifyReport()
    await _capture_page(
        _FakeBrowser(desktop_overflow=0, mobile_overflow=0, has_viewport=True),
        "http://127.0.0.1:8000",
        "/dashboard",
        good_report,
    )
    assert good_report.ok
    assert not good_report.errors
    assert not good_report.warnings


@pytest.mark.asyncio
async def test_verify_probes_infinite_sse_routes_without_hanging() -> None:
    import asyncio
    from collections.abc import AsyncIterator

    from karu.web import event_stream

    async def active_sse(request: Request) -> Response:
        del request

        async def gen() -> AsyncIterator[str]:
            yield "hello"
            while True:
                await asyncio.sleep(60)
                yield "tick"

        return event_stream(gen())

    async def idle_sse(request: Request) -> Response:
        del request

        async def gen() -> AsyncIterator[str]:
            await asyncio.sleep(60)
            yield "never"

        return event_stream(gen())

    def web_routes(router: Router, cfg: Config) -> None:
        del cfg
        mw = (EncryptCookies(), StartSession(), ValidateCSRFToken())
        router.middleware(*mw).group(
            lambda r: (
                r.get("/", _ok_page).name("home"),
                r.get("/about", _about_page).name("about"),
                r.get("/events", active_sse).name("events"),
                r.get("/events/idle", idle_sse).name("events.idle"),
                r.middleware(Authenticate())
                .get("/events/authed", active_sse)
                .name("events.authed"),
            )
        )

    opts = Options(
        routes=Routes(web=web_routes),
        users=ModelUsers(_VerifyUser),
        migrations=_USER_MIGRATIONS,
    )
    async with asyncio.timeout(30.0):
        report = await assert_verified(opts, check_structure=False, strict=True)
    assert report.ok
    assert not report.errors


@pytest.mark.asyncio
async def test_probe_stream_request_reports_timeout() -> None:
    import asyncio

    from karu.verify.probes import _probe_stream_request

    async def hanging_route(request: Request) -> Response:
        del request
        await asyncio.sleep(30)
        return Response(status=200, body=b"late")

    def web_routes(router: Router, cfg: Config) -> None:
        del cfg
        router.get("/hang", hanging_route).name("hang")

    opts = Options(routes=Routes(web=web_routes))
    async with TestClient(opts) as client:
        resp = await _probe_stream_request(client, "GET", "/hang", timeout=0.1)
    assert resp.timed_out is True
    assert resp.status_code == 0


@pytest.mark.asyncio
async def test_verify_config_skip_uris_skips_matching_routes() -> None:
    hits: list[str] = []

    async def custom_route(request: Request) -> Response:
        hits.append(request.path)
        return Response(status=500, body=b"boom")

    def web_routes(router: Router, cfg: Config) -> None:
        del cfg
        router.get("/", _ok_page).name("home")
        router.get("/about", _about_page).name("about")
        router.get("/slow-or-custom", custom_route).name("custom.exact")
        router.get("/custom/stream", custom_route).name("custom.wildcard")

    opts = Options(
        routes=Routes(web=web_routes),
        verify=VerifyConfig(skip_uris=("/slow-or-custom", "/custom/*")),
    )
    report = await assert_verified(opts, check_structure=False, strict=True)
    assert report.ok
    assert hits == []
