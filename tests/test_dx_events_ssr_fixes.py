"""Regression tests for Karu v0.1.0 DX issues from karu-events-ssr (SSR-001..SSR-012)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated

import pytest
from pydantic import BaseModel

from karu import Options, Routes, model
from karu._internal.errors import ForbiddenError, NotFoundError, ScopeError
from karu._internal.json import SecretStr
from karu.auth import set_current_user
from karu.config import DatabaseConfig
from karu.config.env import read_testing_env
from karu.db import open_db
from karu.middleware import MiddlewareStacks
from karu.routing import Router
from karu.session import MemorySessionStore, StartSession, ValidateCSRFToken
from karu.testing import TestClient
from karu.view import ViewEngine, view
from karu.web import Errors, Request, Response, html, json, public_asset_handler

_HTML_ACCEPT = {"Accept": "text/html"}


# ---------------------------------------------------------------------------
# SSR-001: StartSession delegates HttpError to Options.errors.render
# ---------------------------------------------------------------------------


async def test_ssr001_start_session_uses_custom_errors_renderer() -> None:
    store = MemorySessionStore()

    def custom_render(r: Request, exc: BaseException) -> Response | None:
        if isinstance(exc, (ForbiddenError, NotFoundError)):
            return html(
                f"<div class='branded'>{exc.status_code}:{exc.detail}</div>", status=exc.status_code
            )
        return None

    def routes(r: Router) -> None:
        async def deny(req: Request) -> Response:
            req.session.put("touched", True)
            raise ForbiddenError("No access")

        async def missing(req: Request) -> Response:
            del req
            raise NotFoundError("Gone")

        async def csrf_target(req: Request) -> Response:
            del req
            return html("ok")

        r.get("/deny", deny)
        r.get("/missing", missing)
        r.middleware(ValidateCSRFToken()).group(lambda g: g.post("/protected", csrf_target))

    def mw(stacks: MiddlewareStacks) -> None:
        stacks.web.append(StartSession(store, lottery=(0, 100)))

    opts = Options(
        env=read_testing_env({"SESSION_SECURE_COOKIE": "false"}),
        routes=Routes(web=routes),
        middleware=mw,
        errors=Errors(render=custom_render),
    )
    async with TestClient(opts) as client:
        denied = await client.get("/deny", headers=_HTML_ACCEPT)
        denied.assert_status(403).assert_see("<div class='branded'>403:No access</div>")
        denied.assert_cookie("XSRF-TOKEN")
        denied.assert_session_has("touched", True)

        miss = await client.get("/missing", headers=_HTML_ACCEPT)
        miss.assert_status(404).assert_see("<div class='branded'>404:Gone</div>")

        # Fallback to default renderer when custom_render returns None (e.g. CSRF 403)
        csrf_fail = await client.post("/protected", headers=_HTML_ACCEPT)
        csrf_fail.assert_status(403).assert_header("X-CSRF-Error", "token-mismatch")
        csrf_fail.assert_see("CSRF token mismatch.")


# ---------------------------------------------------------------------------
# SSR-003: ModelQuery.where_raw() with safe bound parameters
# ---------------------------------------------------------------------------


@model.dataclass(table="ssr_events")
class SSREvent(model.Model):
    id: Annotated[int | None, model.pk()] = None
    title: str = ""
    city: str = ""


async def test_ssr003_model_query_where_raw_binds_params_safely() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await db.exec(
            "CREATE TABLE ssr_events (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, city TEXT)"
        )
        await db.exec(
            "INSERT INTO ssr_events (title, city) VALUES "
            "('PyCon', 'Vienna'), ('Jazz Night', 'Berlin'), ('Other', 'Prague')"
        )

        found = (
            await model.query(SSREvent, db=db)
            .where_raw("(LOWER(title) LIKE :q OR LOWER(city) LIKE :q)", {"q": "%vienna%"})
            .get()
        )
        assert [e.title for e in found] == ["PyCon"]

        # Injection attempt is bound as literal text and matches nothing
        malicious = (
            await model.query(SSREvent, db=db).where_raw("title = :q", {"q": "' OR '1'='1"}).get()
        )
        assert malicious == []
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# SSR-004 & SSR-006: Built-in SSR Jinja2 helpers + Options.configure_views
# ---------------------------------------------------------------------------


class _EventForm(BaseModel):
    title: str


async def test_ssr004_and_ssr006_view_helpers_and_configure_views(tmp_path: Path) -> None:
    views_dir = tmp_path / "views"
    views_dir.mkdir()
    (views_dir / "form.html").write_text(
        "<form>"
        "{{ csrf_field() }}"
        "{{ method_field('put') }}"
        "<span id='tok'>{{ csrf_token() }}</span>"
        "<span id='old'>{{ old('title', 'fallback') }}</span>"
        "<span id='flash'>{{ flash('success', '') }}</span>"
        "<span id='err'>{{ error('title') or '' }}</span>"
        "<span id='errs'>{{ errors()|length }}</span>"
        "<span id='url'>{{ route('events.show', id=42) }}</span>"
        "<span id='user'>{{ auth_user().name if auth_user() else 'guest' }}</span>"
        "<span id='custom'>{{ 'hi'|shout }}</span>"
        "</form>",
        encoding="utf-8",
    )

    store = MemorySessionStore()

    def configure_views(engine: ViewEngine) -> None:
        engine.env.filters["shout"] = lambda s: f"{str(s).upper()}!"

    def routes(r: Router) -> None:
        async def show_form(req: Request) -> Response:
            if req.query_params.get("auth") == "1":
                set_current_user(SimpleNamespace(name="Ada"))
            return view("form")

        async def show_event(req: Request) -> Response:
            return json({"id": req.path_int("id")})

        async def submit_form(req: Request) -> Response:
            req.session.flash("success", "Saved!")
            await req.validate(_EventForm)
            return html("ok")

        r.get("/form", show_form).name("events.form")
        r.get("/events/{id}", show_event).name("events.show")
        r.post("/events", submit_form).name("events.store")

    def mw(stacks: MiddlewareStacks) -> None:
        stacks.web.append(StartSession(store, lottery=(0, 100)))

    opts = Options(
        env=read_testing_env({"SESSION_SECURE_COOKIE": "false"}),
        views_path=str(views_dir),
        routes=Routes(web=routes),
        middleware=mw,
        configure_views=configure_views,
    )
    async with TestClient(opts) as client:
        first = await client.get("/form", headers=_HTML_ACCEPT)
        first.assert_ok()
        first.assert_see('<input type="hidden" name="_token" value="')
        first.assert_see('<input type="hidden" name="_method" value="PUT">')
        first.assert_see("<span id='old'>fallback</span>")
        first.assert_see("<span id='url'>http://localhost/events/42</span>")
        first.assert_see("<span id='user'>guest</span>")
        first.assert_see("<span id='custom'>HI!</span>")

        authed = await client.get("/form?auth=1", headers=_HTML_ACCEPT)
        authed.assert_ok().assert_see("<span id='user'>Ada</span>")

        # Next unauthenticated request must NOT leak previous request's user
        again = await client.get("/form", headers=_HTML_ACCEPT)
        again.assert_ok().assert_see("<span id='user'>guest</span>")

        # Invalid form submission flashes errors & old input; SSR-010 snapshots session
        bad = await client.post("/events", data={"title": ""}, headers=_HTML_ACCEPT)
        bad.assert_redirect(status=303)
        bad.assert_session_has("success", "Saved!")
        bad.assert_validation_errors("title")

        after = await client.get("/form", headers=_HTML_ACCEPT)
        after.assert_ok().assert_see("<span id='flash'>Saved!</span>")
        after.assert_see("<span id='errs'>1</span>")


def test_ssr004_method_field_rejects_invalid_verbs_and_route_requires_scope(
    tmp_path: Path,
) -> None:
    (tmp_path / "bad_verb.html").write_text("{{ method_field('GET') }}", encoding="utf-8")
    (tmp_path / "no_scope.html").write_text("{{ route('home') }}", encoding="utf-8")
    (tmp_path / "no_sess.html").write_text(
        "{{ csrf_token() }}|{{ old('x', 'def') }}|{{ flash('y', 'f') }}|"
        "{{ errors()|length }}|{{ error('x') or 'none' }}",
        encoding="utf-8",
    )
    engine = ViewEngine(tmp_path)
    assert engine.render("no_sess") == "|def|f|0|none"
    with pytest.raises(ValueError, match="Unsupported spoofed HTTP method"):
        engine.render("bad_verb")
    with pytest.raises(ScopeError, match="route\\(\\)"):
        engine.render("no_scope")


# ---------------------------------------------------------------------------
# SSR-005: public_asset_handler() containment, dotfiles, symlinks, headers
# ---------------------------------------------------------------------------


async def test_ssr005_public_asset_handler_serves_and_blocks_escapes(tmp_path: Path) -> None:
    pub = tmp_path / "public"
    (pub / "css").mkdir(parents=True)
    (pub / "images").mkdir(parents=True)
    (pub / "css" / "app.css").write_text("body { color: red; }", encoding="utf-8")
    (pub / "images" / "logo.svg").write_text("<svg></svg>", encoding="utf-8")
    (pub / ".env").write_text("SECRET=1", encoding="utf-8")
    (pub / "css" / ".hidden").write_text("nope", encoding="utf-8")
    (pub / "hot").write_text("http://localhost:5173", encoding="utf-8")

    outside = tmp_path / "outside.css"
    outside.write_text("body { color: blue; }", encoding="utf-8")
    (pub / "css" / "escape.css").symlink_to(outside)
    (pub / "css" / "dotlink.css").symlink_to(pub / ".env")

    def routes(r: Router) -> None:
        r.get("/static/{path...}", public_asset_handler(pub))

    async with TestClient(Options(routes=Routes(bare=routes))) as client:
        css = await client.get("/static/css/app.css")
        css.assert_ok().assert_header("X-Content-Type-Options", "nosniff")
        css.assert_header("Cache-Control", "public, max-age=3600")
        assert "text/css" in css.headers["content-type"]

        svg = await client.get("/static/images/logo.svg")
        svg.assert_ok().assert_header("X-Content-Type-Options", "nosniff")
        svg.assert_header("Content-Security-Policy", "sandbox; default-src 'none'")

        # Blocked: outside allow_prefixes, traversal, dotfiles, escaping symlink, dotfile symlink
        for blocked in (
            "/static/hot",
            "/static/.env",
            "/static/css/.hidden",
            "/static/css/escape.css",
            "/static/css/dotlink.css",
            "/static/css/../../outside.css",
            "/static/../public/css/app.css",
        ):
            (await client.get(blocked)).assert_not_found()


# ---------------------------------------------------------------------------
# SSR-010: Session snapshot isolation under concurrent TestClient requests
# ---------------------------------------------------------------------------


async def test_ssr010_concurrent_session_snapshots_do_not_bleed() -> None:
    store = MemorySessionStore()

    def routes(r: Router) -> None:
        async def set_tag(req: Request) -> Response:
            tag = req.path_value("tag")
            await asyncio.sleep(0.01)
            req.session.put("tag", tag)
            return html(tag)

        r.get("/tag/{tag}", set_tag)

    def mw(stacks: MiddlewareStacks) -> None:
        stacks.web.append(StartSession(store, lottery=(0, 100)))

    opts = Options(
        env=read_testing_env({"SESSION_SECURE_COOKIE": "false"}),
        routes=Routes(web=routes),
        middleware=mw,
    )
    async with TestClient(opts) as client:
        r1, r2 = await asyncio.gather(
            client.get("/tag/alpha", headers=_HTML_ACCEPT),
            client.get("/tag/beta", headers=_HTML_ACCEPT),
        )
        r1.assert_ok().assert_session_has("tag", "alpha")
        r2.assert_ok().assert_session_has("tag", "beta")


# ---------------------------------------------------------------------------
# SSR-011: Request.path_int() raises NotFoundError (404) instead of 500
# ---------------------------------------------------------------------------


async def test_ssr011_path_int_returns_404_on_non_integer() -> None:
    def routes(r: Router) -> None:
        async def show(req: Request) -> Response:
            return json({"id": req.path_int("id")})

        r.get("/events/{id}", show)

    async with TestClient(Options(routes=Routes(web=routes))) as client:
        (await client.get("/events/123")).assert_ok().assert_json({"id": 123})
        (await client.get("/events/abc")).assert_not_found()
