"""Round-5 web regressions: one error envelope, error views, CSRF 419, throttle headers, urls."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from karu import App, Options, Routes
from karu.config.env import read_testing_env
from karu.errors import HttpError
from karu.rate import Throttle
from karu.session import StartSession, ValidateCSRFToken
from karu.testing import TestClient
from karu.web import Errors, Request, Response, abort, json_response

JSON = {"Accept": "application/json"}


def _envelope(request: Request, exc: BaseException) -> Response | None:
    if isinstance(exc, HttpError):
        return json_response(
            {"error": {"status": exc.status_code, "message": exc.detail, "reason": exc.reason}},
            status=exc.status_code,
            headers=exc.headers,
        )
    return None


# --- ledger#2: abort() goes through Errors(render=...) ----------------------------------------


async def test_abort_goes_through_the_custom_error_renderer() -> None:
    def routes(r: Any) -> None:
        async def aborted(req: Request) -> Response:
            return abort(409, "Already closed", reason="entry-closed")

        r.get("/aborted", aborted)

    opts = Options(
        env=read_testing_env(), routes=Routes(web=routes), errors=Errors(render=_envelope)
    )
    async with TestClient(opts) as client:
        resp = await client.get("/aborted", headers=JSON)
    assert resp.status_code == 409
    assert resp.json() == {
        "error": {"status": 409, "message": "Already closed", "reason": "entry-closed"}
    }
    assert resp.headers["x-karu-reason"] == "entry-closed"


async def test_abort_without_return_still_stops_the_handler() -> None:
    ran: list[str] = []

    def routes(r: Any) -> None:
        async def h(req: Request) -> Response:
            abort(403)
            ran.append("after")
            return json_response({"ok": True})

        r.get("/h", h)

    async with TestClient(Options(env=read_testing_env(), routes=Routes(web=routes))) as client:
        resp = await client.get("/h", headers=JSON)
    assert resp.status_code == 403
    assert resp.json() == {"message": "Forbidden"}
    assert ran == []


def test_http_error_accepts_a_per_instance_reason() -> None:
    exc = HttpError("gone", status_code=410, reason="book-retired")
    assert exc.reason == "book-retired"
    assert HttpError("x").reason is None


# --- clinic#7: errors/<status>.html views for HTML requests ------------------------------------


async def test_html_error_views_render_by_status_then_class(tmp_path: Path) -> None:
    (tmp_path / "errors").mkdir()
    (tmp_path / "errors" / "404.html").write_text("<p>missing {{ status }}: {{ message }}</p>")
    (tmp_path / "errors" / "4xx.html").write_text("<p>client {{ status }}</p>")

    def routes(r: Any) -> None:
        async def gone(req: Request) -> Response:
            return abort(410)

        r.get("/gone", gone)

    opts = Options(env=read_testing_env(), routes=Routes(web=routes), views_path=str(tmp_path))
    async with TestClient(opts) as client:
        missing = await client.get("/nope", headers={"Accept": "text/html"})
        gone = await client.get("/gone", headers={"Accept": "text/html"})
        api = await client.get("/nope", headers=JSON)
    assert missing.status_code == 404
    assert missing.text == "<p>missing 404: Page not found.</p>"
    assert gone.status_code == 410 and gone.text == "<p>client 410</p>"
    assert api.json() == {"message": "Not Found"}


# --- clinic#7: CSRF failures are 419 with a distinct reason when the cookie is missing ----------


def _csrf_app() -> Options:
    def routes(r: Any) -> None:
        async def page(req: Request) -> Response:
            return json_response({"ok": True})

        r.get("/form", page)
        r.post("/submit", page)

    def mw(stacks: Any) -> None:
        stacks.web.append(StartSession(), ValidateCSRFToken())

    return Options(
        env=read_testing_env({"SESSION_SECURE_COOKIE": "false"}),
        routes=Routes(web=routes),
        middleware=mw,
    )


async def test_csrf_mismatch_is_419_and_names_a_missing_session_cookie() -> None:
    async with TestClient(_csrf_app()) as client:
        no_cookie = await client.post("/submit", headers=JSON)
        assert no_cookie.status_code == 419
        assert no_cookie.headers["x-karu-reason"] == "csrf-session-missing"
        assert "SESSION_SECURE_COOKIE" in no_cookie.json()["message"]
        assert no_cookie.headers["x-csrf-error"] == "token-mismatch"

        await client.get("/form")
        wrong = await client.post("/submit", headers={**JSON, "X-CSRF-TOKEN": "bad"})
        assert wrong.status_code == 419
        assert wrong.headers["x-karu-reason"] == "csrf-token-mismatch"

        large = await client.post(
            "/submit", headers=JSON, json={"_token": "bad", "x": [0] * 200_000}
        )
        assert large.status_code == 413


# --- ledger#3: Throttle headers on raised errors -----------------------------------------------


async def test_throttle_headers_are_attached_to_error_responses() -> None:
    def routes(r: Any) -> None:
        async def boom(req: Request) -> Response:
            raise HttpError("nope", status_code=422)

        r.post("/limited", boom).middleware(Throttle(5, 60))

    async with TestClient(Options(env=read_testing_env(), routes=Routes(web=routes))) as client:
        resp = await client.post("/limited", headers=JSON)
    assert resp.status_code == 422
    assert resp.headers["x-ratelimit-limit"] == "5"
    assert resp.headers["x-ratelimit-remaining"] == "4"


# --- clinic#3: urls.to() passes absolute URLs through --------------------------------------------


def test_urls_to_passes_absolute_urls_through() -> None:
    def web(r: Any) -> None:
        async def noop(req: Request) -> Response:
            return json_response({})

        r.get("/a/{id}", noop).name("a")

    app = App(Options(routes=Routes(web=web), env=read_testing_env({"APP_URL": "https://c.test"})))
    absolute = app.urls.route("a", 1)
    assert absolute == "https://c.test/a/1"
    assert app.urls.to(absolute) == absolute
    assert app.urls.to("//cdn.test/x.js") == "//cdn.test/x.js"
    assert app.urls.to("/b", {"q": 1}) == "https://c.test/b?q=1"
