"""Regression tests for Karu v0.1.0 DX issues from karu-shop-inertia (SHOP-001..SHOP-008)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast
from urllib.parse import unquote

import pytest
from pydantic import BaseModel, Field

from karu import Options, Routes
from karu._internal.errors import ValidationError
from karu.config.env import read_testing_env
from karu.console.builtin import RouteListCommand
from karu.console.command import ConsoleContext
from karu.crypt import generate_key
from karu.inertia import InertiaMiddleware
from karu.middleware import MiddlewareStacks
from karu.routing import Router
from karu.scaffold import generator as scaffold_gen
from karu.session import (
    CookieSessionStore,
    EncryptCookies,
    MemorySessionStore,
    StartSession,
    ValidateCSRFToken,
)
from karu.storage import S3Config, S3Disk, mount_storage_routes
from karu.testing import TestClient
from karu.validation import HandlePrecognition, validate_request
from karu.web import Request, Response, html, json_response
from karu.web import back as redirect_back
from karu.web.input import wants_json_accept


class _CouponForm(BaseModel):
    code: str = Field(min_length=4)


def _inertia_headers(**extra: str) -> dict[str, str]:
    headers = {
        "X-Inertia": "true",
        "X-Inertia-Version": "v1",
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "text/html, application/xhtml+xml",
    }
    headers.update(extra)
    return headers


def _make_inertia_app(
    tmp_path: Path,
    routes_fn: Any,
    *,
    session_store: Any = None,
    use_cookie_store: bool = False,
    with_csrf: bool = False,
) -> Options:
    views_dir = tmp_path / "resources" / "views"
    views_dir.mkdir(parents=True, exist_ok=True)
    (views_dir / "app.html").write_text(
        "<!doctype html><html><head>{{ inertia_head }}</head>"
        "<body>{{ inertia_body }}</body></html>",
        encoding="utf-8",
    )

    def _mw(stacks: MiddlewareStacks) -> None:
        if with_csrf:
            stacks.web.append(EncryptCookies(except_=("XSRF-TOKEN",)))
        if session_store is not None:
            stacks.web.append(StartSession(session_store, lottery=(0, 100)))
        else:
            stacks.web.append(StartSession(lottery=(0, 100)))
        if with_csrf:
            stacks.web.append(ValidateCSRFToken())
        stacks.web.append(InertiaMiddleware())

    env = read_testing_env(
        {
            "APP_KEY": generate_key(),
            "APP_ENV": "testing",
            "SESSION_SECURE_COOKIE": "false",
            "SESSION_DRIVER": "cookie" if use_cookie_store else "memory",
        },
        root=tmp_path,
    )
    return Options(
        env=env,
        routes=Routes(web=routes_fn),
        middleware=_mw,
        inertia_version="v1",
    )


# ---------------------------------------------------------------------------
# SHOP-001: _copy_tree skips cache directories and starter .gitignore lists them
# ---------------------------------------------------------------------------


def test_copy_tree_skips_caches_and_gitignore_lists_them(tmp_path: Path) -> None:
    src = tmp_path / "tpl"
    (src / ".ruff_cache").mkdir(parents=True)
    (src / ".ruff_cache" / "cached").write_text("x", encoding="utf-8")
    (src / ".pytest_cache").mkdir(parents=True)
    (src / ".pytest_cache" / "state").write_text("y", encoding="utf-8")
    (src / "__pycache__").mkdir(parents=True)
    (src / "__pycache__" / "mod.pyc").write_bytes(b"z")
    (src / "app.py").write_text("name = '{{app_name}}'\n", encoding="utf-8")

    dst = tmp_path / "out"
    scaffold_gen._copy_tree(src, dst, {"{{app_name}}": "Shop"})
    assert (dst / "app.py").read_text(encoding="utf-8") == "name = 'Shop'\n"
    assert not (dst / ".ruff_cache").exists()
    assert not (dst / ".pytest_cache").exists()
    assert not (dst / "__pycache__").exists()

    starter_gitignore = (
        Path(scaffold_gen.__file__).resolve().parent.parent / "_starter_template" / ".gitignore"
    ).read_text(encoding="utf-8")
    assert ".ruff_cache/" in starter_gitignore
    assert ".pytest_cache/" in starter_gitignore


# ---------------------------------------------------------------------------
# SHOP-002: StartSession persists _token before writing session / cookie
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("store_kind", ["memory", "cookie"])
async def test_first_csrf_post_succeeds_after_fresh_get(tmp_path: Path, store_kind: str) -> None:
    store = MemorySessionStore() if store_kind == "memory" else None

    def _routes(router: Router) -> None:
        async def form(request: Request) -> Response:
            del request
            return html("<form>login</form>")

        async def submit(request: Request) -> Response:
            del request
            return json_response({"ok": True})

        router.get("/login", form)
        router.post("/login", submit)

    opts = _make_inertia_app(
        tmp_path,
        _routes,
        session_store=store,
        use_cookie_store=(store_kind == "cookie"),
        with_csrf=True,
    )
    async with TestClient(opts) as client:
        first = await client.get("/login", headers={"Accept": "text/html"})
        first.assert_ok()
        xsrf = first.cookies.get("XSRF-TOKEN", "")
        assert xsrf
        if store is not None:
            sid = next(iter(store._entries))
            stored = await store.read(sid)
            assert stored is not None
            assert stored.get("_token") == xsrf

        posted = await client.post(
            "/login",
            headers={"X-XSRF-TOKEN": unquote(xsrf), "Accept": "application/json"},
            json={"email": "a@example.com"},
        )
        posted.assert_ok().assert_json({"ok": True})
    assert isinstance(CookieSessionStore, type)


# ---------------------------------------------------------------------------
# SHOP-003, SHOP-004, SHOP-005: Inertia validation, error bags, previous_url
# ---------------------------------------------------------------------------


async def test_inertia_validation_bags_and_previous_url(tmp_path: Path) -> None:
    assert wants_json_accept("*/*") is True

    def _routes(router: Router) -> None:
        async def checkout(request: Request) -> Response:
            return await request.app.inertia.render(request, "Checkout", {"ok": True})

        async def apply_coupon(request: Request) -> Response:
            await validate_request(request, _CouponForm)
            return redirect_back(request)

        async def apply_explicit(request: Request) -> Response:
            await validate_request(request, _CouponForm, bag="shipping")
            return redirect_back(request)

        async def direct_error(request: Request) -> Response:
            del request
            raise ValidationError({"code": ["bad"]})

        async def back_only(request: Request) -> Response:
            return redirect_back(request, fallback="/")

        router.get("/checkout", checkout)
        router.post("/checkout/coupon", apply_coupon)
        router.post("/checkout/explicit", apply_explicit)
        router.post("/checkout/direct", direct_error)
        router.post("/checkout/back", back_only)
        router.middleware(HandlePrecognition()).precognitive().post("/precog", apply_coupon)

    store = MemorySessionStore()
    opts = _make_inertia_app(tmp_path, _routes, session_store=store)
    async with TestClient(opts) as client:
        # SHOP-005: Inertia GET updates previous_url even with X-Requested-With / */*
        nav = await client.get(
            "/checkout",
            headers={"X-Inertia": "true", "X-Inertia-Version": "v1"},
        )
        nav.assert_ok()
        # Partial reload must NOT overwrite previous_url
        partial = await client.get(
            "/checkout?partial=1",
            headers=_inertia_headers(
                **{
                    "X-Inertia-Partial-Component": "Checkout",
                    "X-Inertia-Partial-Data": "ok",
                }
            ),
        )
        partial.assert_ok()
        back_res = await client.post("/checkout/back", follow_redirects=False)
        back_res.assert_status(302)
        assert back_res.headers["location"].endswith("/checkout")

        # SHOP-003 + SHOP-004: real @inertiajs/core headers redirect 303 with error bag
        bad_coupon = await client.post(
            "/checkout/coupon",
            headers=_inertia_headers(**{"X-Inertia-Error-Bag": "coupon"}),
            json={"code": "x"},
            follow_redirects=False,
        )
        bad_coupon.assert_status(303)
        assert bad_coupon.headers["location"].endswith("/checkout")
        after_coupon = await client.get(
            "/checkout", headers=_inertia_headers(**{"X-Inertia-Error-Bag": "coupon"})
        )
        assert "coupon" in after_coupon.json()["props"]["errors"]
        assert "code" in after_coupon.json()["props"]["errors"]["coupon"]

        # SHOP-003: TestClient default Accept: */* with X-Inertia: true also redirects 303
        bad_default = await client.post(
            "/checkout/direct",
            headers={"X-Inertia": "true", "X-Inertia-Error-Bag": "direct"},
            json={"code": "x"},
            follow_redirects=False,
        )
        bad_default.assert_status(303)
        after_direct = await client.get(
            "/checkout", headers=_inertia_headers(**{"X-Inertia-Error-Bag": "direct"})
        )
        assert after_direct.json()["props"]["errors"] == {"direct": {"code": ["bad"]}}

        # SHOP-004: explicit bag= overrides X-Inertia-Error-Bag
        bad_explicit = await client.post(
            "/checkout/explicit",
            headers=_inertia_headers(**{"X-Inertia-Error-Bag": "coupon"}),
            json={"code": "x"},
            follow_redirects=False,
        )
        bad_explicit.assert_status(303)
        after_explicit = await client.get(
            "/checkout", headers=_inertia_headers(**{"X-Inertia-Error-Bag": "shipping"})
        )
        assert "shipping" in after_explicit.json()["props"]["errors"]

        # Precognition still returns 422 JSON even with X-Inertia: true
        precog = await client.post(
            "/precog",
            headers=_inertia_headers(Precognition="true"),
            json={"code": "x"},
        )
        precog.assert_status(422).assert_validation_errors(["code"])

        # Non-Inertia XHR still returns 422 JSON
        xhr = await client.post(
            "/checkout/coupon",
            headers={"X-Requested-With": "XMLHttpRequest", "Accept": "text/html"},
            json={"code": "x"},
        )
        xhr.assert_status(422).assert_validation_errors(["code"])


# ---------------------------------------------------------------------------
# SHOP-006: mount_storage_routes fails fast on private disks lacking verifier
# ---------------------------------------------------------------------------


def test_mount_storage_routes_rejects_private_s3_disk() -> None:
    private_s3 = S3Disk(S3Config(bucket="demo", endpoint="http://127.0.0.1:9000", allow_http=True))
    router = Router()
    with pytest.raises(TypeError, match="verify_signed_request"):
        mount_storage_routes(router, private_s3, prefix="/s3")

    public_s3 = S3Disk(
        S3Config(bucket="demo", endpoint="http://127.0.0.1:9000", allow_http=True, public=True)
    )
    mount_storage_routes(router, public_s3, prefix="/pub")
    assert len(router.routes) == 2


# ---------------------------------------------------------------------------
# SHOP-007 & SHOP-008: RouteGroup verb shortcuts and route:list no_wrap_columns
# ---------------------------------------------------------------------------


async def test_route_group_shortcuts_and_route_list_nowrap() -> None:
    async def ok(_r: Request) -> Response:
        return json_response({"ok": True})

    def _routes(router: Router) -> None:
        g = router.prefix("/api")
        g.get("/get", ok)
        g.post("/post", ok)
        g.put("/put", ok)
        g.patch("/patch", ok)
        g.delete("/delete", ok)
        g.options("/options", ok)
        g.any("/any", ok)
        g.match(("GET", "POST"), "/match", ok)

    opts = Options(env=read_testing_env({"APP_KEY": generate_key()}), routes=Routes(bare=_routes))
    async with TestClient(opts) as client:
        for path in ("/api/get", "/api/any", "/api/match"):
            (await client.get(path)).assert_ok()
        (await client.post("/api/post")).assert_ok()
        (await client.put("/api/put")).assert_ok()
        (await client.patch("/api/patch")).assert_ok()
        (await client.delete("/api/delete")).assert_ok()
        (await client.options("/api/options")).assert_ok()

    captured: dict[str, Any] = {}

    class _FakeCtx:
        class _App:
            options = opts

            @staticmethod
            def route_entries() -> tuple[Any, ...]:
                return ()

        app = _App()

        def __init__(self) -> None:
            self.params: dict[str, Any] = {"json": False, "verbose": False}

        def require_app(self) -> _App:
            return self.app

        def table(
            self,
            headers: Any,
            rows: Any,
            *,
            title: str = "",
            no_wrap_columns: tuple[str, ...] = (),
        ) -> None:
            captured["headers"] = headers
            captured["rows"] = rows
            captured["title"] = title
            captured["no_wrap_columns"] = no_wrap_columns

    rc = await RouteListCommand().handle(cast(ConsoleContext, _FakeCtx()))
    assert rc == 0
    assert {"Methods", "URI", "Name", "Stack", "MW"}.issubset(set(captured["no_wrap_columns"]))
