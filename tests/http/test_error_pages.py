"""Errors answer with the right status, say what went wrong and reach the log."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest

from karu import App, Options, Routes, StartupError
from karu.config import LogConfig
from karu.config.env import read_testing_env
from karu.db import CheckViolationError, NotFoundError, UniqueViolationError, translate_db_error
from karu.log.logger import create_logger
from karu.middleware import MiddlewareStacks, Next
from karu.routing import Router
from karu.session import MemorySessionStore, StartSession, ValidateCSRFToken
from karu.testing import TestClient
from karu.view import ViewEngine
from karu.web import (
    Errors,
    ForbiddenError,
    Request,
    Response,
    TooManyAttemptsError,
    html,
    json_response,
)

_HTML = {"Accept": "text/html"}
_JSON = {"Accept": "application/json"}


def _options(routes: Any, *, env: dict[str, str] | None = None, **kw: Any) -> Options:
    store = MemorySessionStore()

    def mw(stacks: MiddlewareStacks) -> None:
        stacks.web.append(StartSession(store, lottery=(0, 100)))

    values = {"SESSION_SECURE_COOKIE": "false", **(env or {})}
    return Options(env=read_testing_env(values), routes=Routes(web=routes), middleware=mw, **kw)


async def test_the_default_reporter_logs_the_traceback() -> None:
    async def boom(request: Request) -> Response:
        raise KeyError("price")

    stream = io.StringIO()
    async with TestClient(_options(lambda r: r.get("/boom", boom))) as client:
        client.app.logger = create_logger(LogConfig(format="json"), stream=stream)
        (await client.get("/boom", headers=_JSON)).assert_status(500)
    assert "Traceback (most recent call last)" in stream.getvalue()
    assert "in boom" in stream.getvalue()


async def test_the_traceback_in_the_log_is_redacted() -> None:
    async def boom(request: Request) -> Response:
        raise RuntimeError("failed at https://bob:hunter2@example.com/x?token=abc123")

    stream = io.StringIO()
    async with TestClient(_options(lambda r: r.get("/boom", boom))) as client:
        client.app.logger = create_logger(LogConfig(format="json"), stream=stream)
        await client.get("/boom", headers=_JSON)
    assert "Traceback" in stream.getvalue()
    assert "hunter2" not in stream.getvalue()
    assert "abc123" not in stream.getvalue()


async def test_debug_answers_hide_the_secrets_that_the_log_hides() -> None:
    async def boom(request: Request) -> Response:
        raise RuntimeError("pin_code=hunter2 sent swordfish and a=1; csrf-token=zz; sid=marlin")

    options = _options(
        lambda r: r.get("/boom", boom), env={"APP_DEBUG": "true"}, log_secret_keys=("pin_code",)
    )
    headers = {
        "Pin-Code": "swordfish",
        "Referer": "http://h/reset?token=hunter2&page=1",
        "Cookie": "a=1; csrf-token=zz; sid=marlin",
    }
    async with TestClient(options) as client:
        for accept in (_HTML, _JSON):
            text = (await client.get("/boom", headers=headers | accept)).text
            assert "RuntimeError" in text
            assert "[REDACTED]" in text
            assert "hunter2" not in text
            assert "swordfish" not in text
            assert "marlin" not in text


async def test_debug_answers_hide_the_parts_of_a_login() -> None:
    async def boom(request: Request) -> Response:
        raise RuntimeError("no user for abc123, session s3ss10n is gone, not t0ken-x abc,de-xyz")

    options = _options(lambda r: r.get("/boom", boom), env={"APP_DEBUG": "true"})
    headers = {
        **_JSON,
        "Authorization": "Bearer abc123",
        "Cookie": 'a=1; sid="s3ss10n"; b=abc,de-xyz',
    }
    headers["X-Auth-Token"] = "Bearer t0ken-x"
    async with TestClient(options) as client:
        text = (await client.get("/boom", headers=headers)).text
        assert (
            "no user for [REDACTED], session [REDACTED] is gone, not [REDACTED] [REDACTED]" in text
        )


async def test_a_header_cannot_uncover_a_secret_on_the_debug_page() -> None:
    async def boom(request: Request) -> Response:
        raise RuntimeError("password=abc-hunter2")

    options = _options(lambda r: r.get("/boom", boom), env={"APP_DEBUG": "true"})
    async with TestClient(options) as client:
        for value in ("password", "=", "abc", "password=a"):
            page = await client.get("/boom", headers={**_JSON, "X-Api-Key": value})
            assert "hunter2" not in page.text


async def test_database_errors_answer_with_their_status() -> None:
    async def missing(request: Request) -> Response:
        raise NotFoundError("SELECT secret_column FROM things")

    async def duplicate(request: Request) -> Response:
        raise UniqueViolationError("UNIQUE constraint failed: users.email")

    def routes(r: Router) -> None:
        r.get("/missing", missing)
        r.get("/duplicate", duplicate)

    def show(request: Request, exc: BaseException) -> Response | None:
        assert isinstance(exc, (NotFoundError, UniqueViolationError))  # hooks get the original
        return None

    async with TestClient(_options(routes, errors=Errors(render=show))) as client:
        page = await client.get("/missing", headers=_HTML)
        page.assert_status(404)
        assert "secret_column" not in page.text
        first = await client.get("/missing", headers=_JSON)
        first.assert_status(404).assert_json({"message": "Not Found"})
        second = await client.get("/duplicate", headers=_JSON)
        second.assert_status(409).assert_json({"message": "This already exists."})
    assert str(UniqueViolationError("users.email")) == "users.email"


def test_check_violations_have_their_own_class() -> None:
    class _Error(Exception):
        sqlstate = "23514"

    assert isinstance(translate_db_error(_Error("x"), "postgresql"), CheckViolationError)


async def test_returning_a_dict_names_the_mistake() -> None:
    async def wrong(request: Request) -> Any:
        return {"ok": True}

    async with TestClient(_options(lambda r: r.get("/wrong", wrong))) as client:
        response = await client.get("/wrong", headers=_JSON)
    response.assert_status(500)
    assert "returned dict instead of a Response" in response.json()["message"]


async def test_lockout_goes_back_to_the_form_with_the_wait() -> None:
    async def form(request: Request) -> Response:
        return json_response({"errors": request.session.errors()})

    async def login(request: Request) -> Response:
        raise TooManyAttemptsError(retry_after=42, field="email")

    def routes(r: Router) -> None:
        r.get("/login", form)
        r.post("/login", login)

    async with TestClient(_options(routes)) as client:
        await client.get("/login")
        locked = await client.post("/login", headers={**_HTML, "Referer": "http://localhost/login"})
        locked.assert_status(303).assert_header("Retry-After", "42")
        assert "wait 42 s" in (await client.get("/login")).text
        refused = await client.post("/login", headers=_JSON)
        refused.assert_status(429)


async def test_expected_errors_get_a_short_page_and_server_errors_a_folded_one() -> None:
    async def boom(request: Request) -> Response:
        nothing: Any = None
        return json_response({"at": Path(nothing)})

    async with TestClient(_options(lambda r: r.get("/boom", boom))) as client:
        missing = await client.get("/nope", headers=_HTML)
        missing.assert_status(404)
        assert "Traceback" not in missing.text
        crashed = await client.get("/boom", headers=_HTML)
        assert client.app.theme_stylesheet.url in crashed.text
    crashed.assert_status(500)
    assert "Traceback" in crashed.text
    assert "library frame" in crashed.text
    assert "test_error_pages.py" in crashed.text


async def test_the_production_page_hides_cookie_settings() -> None:
    async def save(request: Request) -> Response:
        return html("ok")

    def routes(r: Router) -> None:
        r.middleware(ValidateCSRFToken()).group(lambda g: g.post("/save", save))

    async with TestClient(_options(routes, env={"APP_DEBUG": "false"})) as client:
        response = await client.post("/save", headers=_HTML)
    response.assert_status(419)
    assert "SESSION_SECURE_COOKIE" not in response.text
    assert "<title>419 — Page Expired" in response.text
    assert "<h1>Page Expired</h1>" in response.text
    assert "<p>This page expired. Please try again.</p>" in response.text
    assert 'dir="ltr"' in response.text


async def test_the_debug_419_page_keeps_title_and_heading_concise() -> None:
    async def save(request: Request) -> Response:
        return html("ok")

    def routes(r: Router) -> None:
        r.middleware(ValidateCSRFToken()).group(lambda g: g.post("/save", save))

    async with TestClient(_options(routes, env={"APP_DEBUG": "true"})) as client:
        response = await client.post("/save", headers=_HTML)
    response.assert_status(419)
    assert "<title>419 — Page Expired" in response.text
    assert "<h1>Page Expired</h1>" in response.text
    assert "SESSION_SECURE_COOKIE" in response.text
    # Debug hint lives in a secondary paragraph, never in <title> or <h1>.
    title_part = response.text.split("<title>", 1)[1].split("</title>", 1)[0]
    h1_part = response.text.split("<h1>", 1)[1].split("</h1>", 1)[0]
    assert "SESSION_SECURE_COOKIE" not in title_part
    assert "SESSION_SECURE_COOKIE" not in h1_part
    assert ".notice p{" in response.text and "overflow-wrap:anywhere" in response.text


async def test_a_fallback_in_a_group_has_the_group_middleware() -> None:
    async def not_found(request: Request) -> Response:
        return html("session" if request.session is not None else "none", status=404)

    def routes(r: Router) -> None:
        r.middleware(ValidateCSRFToken()).group(lambda g: g.fallback(not_found))

    async with TestClient(_options(routes)) as client:
        page = await client.get("/nope", headers=_HTML)
        page.assert_status(404).assert_see("session")
        for path, accept in (("/api/nope", _HTML), ("/logo.png", {"Accept": "image/*"})):
            other = await client.get(path, headers=accept)
            other.assert_status(404)
            assert "session" not in other.text


def test_a_fallback_cannot_be_under_a_prefix() -> None:
    async def not_found(request: Request) -> Response:
        return html("x")

    router = Router()
    try:
        router.prefix("/admin").group(lambda g: g.fallback(not_found))
    except ValueError as exc:
        assert "fallback()" in str(exc)
    else:
        raise AssertionError("expected a ValueError")


async def test_a_render_hook_with_a_wrong_result_is_reported() -> None:
    async def boom(request: Request) -> Response:
        raise KeyError("x")

    def wrong(request: Request, exc: BaseException) -> Any:
        return {"oops": True}

    errors = Errors(render=wrong)
    stream = io.StringIO()
    async with TestClient(_options(lambda r: r.get("/boom", boom), errors=errors)) as client:
        client.app.logger = create_logger(LogConfig(format="json"), stream=stream)
        (await client.get("/boom", headers=_JSON)).assert_status(500)
    assert "returned dict instead of a Response or None" in stream.getvalue()


async def test_a_themed_page_never_sees_the_database_message(tmp_path: Path) -> None:
    async def duplicate(request: Request) -> Response:
        raise UniqueViolationError("UNIQUE constraint failed: users.secret_column")

    (tmp_path / "errors").mkdir()
    (tmp_path / "errors" / "409.html").write_text("themed: {{ exception }}", encoding="utf-8")
    options = _options(lambda r: r.get("/duplicate", duplicate))
    async with TestClient(options) as client:
        client.app._views = ViewEngine(tmp_path)
        page = await client.get("/duplicate", headers=_HTML)
    page.assert_status(409).assert_see("themed: This already exists.")
    assert "secret_column" not in page.text


async def test_an_api_fallback_still_registers() -> None:
    async def not_found(request: Request) -> Response:
        return json_response({"by": "api"}, status=404)

    options = Options(env=read_testing_env({}), routes=Routes(api=lambda r: r.fallback(not_found)))
    async with TestClient(options) as client:
        (await client.get("/nope", headers=_JSON)).assert_json({"by": "api"})


async def test_a_grouped_api_fallback_runs_the_group_of_the_api_stack() -> None:
    async def not_found(request: Request) -> Response:
        return json_response({"by": "api"}, status=404)

    async def guard(request: Request, next: Next) -> Response:
        raise ForbiddenError()

    def routes(r: Router) -> None:
        r.middleware(guard).group(lambda g: g.fallback(not_found))

    options = Options(env=read_testing_env({}), routes=Routes(api=routes))
    async with TestClient(options) as client:
        (await client.get("/api/nope", headers=_JSON)).assert_status(403)


async def test_a_package_shows_its_own_error_pages(tmp_path: Path) -> None:
    async def missing(request: Request) -> Response:
        raise NotFoundError()

    async def refused(request: Request) -> Response:
        raise ForbiddenError()

    async def failed(request: Request) -> Response:
        raise RuntimeError("secret detail")

    def routes(router: Router) -> None:
        router.error_views("billing").prefix("/billing").group(package_routes)
        router.get("/missing", missing).name("billing.name-of-the-app")

    def package_routes(router: Router) -> None:
        router.get("/missing", missing)
        router.get("/refused", refused)
        router.prefix("/deep").group(lambda deep: deep.get("/failed", failed))

    app_views, package_views = tmp_path / "views", tmp_path / "package"
    for folder, owner in ((app_views, "app"), (package_views, "package")):
        (folder / "errors").mkdir(parents=True)
        (folder / "errors/404.html").write_text(f"{owner}: {{{{ message }}}}")
    (app_views / "errors/403.html").write_text("app: no")
    (package_views / "errors/5xx.html").write_text("package: {{ message }}")

    env = {"APP_DEBUG": "false"}
    options = _options(
        routes,
        env=env,
        views_path=str(app_views),
        register=lambda r: r.views("billing", package_views),
    )
    async with TestClient(options) as client:
        shown = {
            path: (await client.get(path, headers=_HTML)).text
            for path in ("/billing/missing", "/billing/refused", "/billing/deep/failed", "/missing")
        }
    assert shown["/billing/missing"].startswith("package: ")
    assert shown["/billing/refused"] == "app: no"
    assert (
        shown["/billing/deep/failed"]
        == "package: Something went wrong on our side. Please try again in a moment."
    )
    assert shown["/missing"].startswith("app: ")


def test_error_views_of_an_unknown_namespace_stop_the_app() -> None:
    def routes(router: Router) -> None:
        router.error_views("biling").get("/", _never)

    with pytest.raises(StartupError, match="biling"):
        App(Options(env=read_testing_env(), routes=Routes(web=routes)))


async def _never(request: Request) -> Response:
    raise NotImplementedError


async def test_multiple_error_reporters_all_run_and_stay_isolated() -> None:
    seen: list[str] = []

    def pkg_a_report(exc: BaseException, request: Request) -> None:
        seen.append(f"a:{type(exc).__name__}")
        raise RuntimeError("reporter a broke")

    async def pkg_b_report(exc: BaseException, request: Request) -> None:
        seen.append(f"b:{request.path}")

    def app_report(exc: BaseException, request: Request) -> None:
        seen.append(f"app:{exc}")

    class _PkgA:
        def register(self, r: Any) -> None:
            r.errors(Errors(report=pkg_a_report))

    class _PkgB:
        def register(self, r: Any) -> None:
            r.errors(Errors(report=pkg_b_report))

    async def boom(request: Request) -> Response:
        raise ValueError("kaboom")

    stream = io.StringIO()
    options = Options(
        env=read_testing_env({"APP_DEBUG": "false"}),
        packages=(_PkgA(), _PkgB()),
        routes=Routes(web=lambda r: r.get("/boom", boom)),
        errors=Errors(report=app_report),
    )
    async with TestClient(options) as client:
        client.app.logger = create_logger(LogConfig(format="json"), stream=stream)
        (await client.get("/boom", headers=_JSON)).assert_status(500)

    assert seen == ["a:ValueError", "b:/boom", "app:kaboom"]
    assert "reporter a broke" in stream.getvalue()


async def test_multiple_error_renderers_try_app_first_then_packages() -> None:
    calls: list[str] = []

    def pkg_a_render(request: Request, exc: BaseException) -> Response | None:
        calls.append("pkg_a")
        if request.path.startswith("/billing"):
            return html("pkg_a", status=404)
        if request.path == "/broken-pkg":
            raise RuntimeError("pkg_a render broke")
        return None

    async def pkg_b_render(request: Request, exc: BaseException) -> Response | None:
        calls.append("pkg_b")
        if request.path in ("/admin", "/broken-pkg"):
            return html("pkg_b", status=404)
        return None

    def app_render(request: Request, exc: BaseException) -> Any:
        calls.append("app")
        if request.path == "/billing/override":
            return html("app_override", status=404)
        if request.path == "/app-bad-result":
            return "not-a-response"
        return None

    class _PkgA:
        def register(self, r: Any) -> None:
            r.errors(Errors(render=pkg_a_render))

    class _PkgB:
        def register(self, r: Any) -> None:
            r.errors(Errors(render=pkg_b_render))

    async def missing(request: Request) -> Response:
        raise NotFoundError()

    def routes(r: Router) -> None:
        for path in (
            "/billing/override",
            "/billing/one",
            "/admin",
            "/broken-pkg",
            "/app-bad-result",
            "/plain",
        ):
            r.get(path, missing)

    stream = io.StringIO()
    options = Options(
        env=read_testing_env({"APP_DEBUG": "false"}),
        packages=(_PkgA(), _PkgB()),
        routes=Routes(web=routes),
        errors=Errors(render=app_render),
    )
    async with TestClient(options) as client:
        client.app.logger = create_logger(LogConfig(format="json"), stream=stream)

        calls.clear()
        assert (await client.get("/billing/override", headers=_HTML)).text == "app_override"
        assert calls == ["app"]

        calls.clear()
        assert (await client.get("/billing/one", headers=_HTML)).text == "pkg_a"
        assert calls == ["app", "pkg_a"]

        calls.clear()
        assert (await client.get("/admin", headers=_HTML)).text == "pkg_b"
        assert calls == ["app", "pkg_a", "pkg_b"]

        # A broken earlier renderer is reported and does not hide later renderers
        calls.clear()
        assert (await client.get("/broken-pkg", headers=_HTML)).text == "pkg_b"
        assert calls == ["app", "pkg_a", "pkg_b"]

        # A renderer returning a wrong type is reported and falls through cleanly
        calls.clear()
        (await client.get("/app-bad-result", headers=_JSON)).assert_status(404)
        assert calls == ["app", "pkg_a", "pkg_b"]

        # When all renderers return None, the default renderer answers
        calls.clear()
        (await client.get("/plain", headers=_JSON)).assert_status(404)
        assert calls == ["app", "pkg_a", "pkg_b"]

    logs = stream.getvalue()
    assert "pkg_a render broke" in logs
    assert "returned str instead of a Response or None" in logs
