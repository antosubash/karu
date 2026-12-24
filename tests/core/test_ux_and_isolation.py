"""Regression tests for Issue #22: maintainability follow-ups, cookie isolation, and starter UX."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Any

import httpx2
import pytest
from starlette.datastructures import Headers, MutableHeaders

from app.bootstrap import create_options
from karu import App, Options, Routes, model
from karu._internal.clock import FrozenClock
from karu._internal.errors import PayloadTooLargeError
from karu._internal.json import SecretStr
from karu.config import DatabaseConfig, read_testing_env
from karu.crypt import Encrypter, generate_key
from karu.db import open_db
from karu.model import _columns as model_columns
from karu.model import _helpers as model_helpers
from karu.routing import Router
from karu.schema import Schema
from karu.storage import MemoryDisk, mount_storage_routes
from karu.testing import TestClient
from karu.testing._cookies import ScopedCookieJar
from karu.view import assets as view_assets
from karu.vite import assets as vite_assets
from karu.web import Request, Response, file, public_asset_handler, text
from karu.web import static as web_static
from karu.web._mime import STATIC_MIME_TYPES, UNSANDBOXED_STATIC_EXTS
from karu.web.body import BoundedReceive
from karu.web.send import send_file


@pytest.mark.asyncio
async def test_storage_upload_reuses_bounded_receive_for_chunked_and_kernel_cap() -> None:
    enc = Encrypter(generate_key())
    clock = FrozenClock(datetime(2026, 12, 20, 12, 0, tzinfo=UTC))
    disk = MemoryDisk(public=False, encrypter=enc, clock=clock)

    def _routes(r: Router) -> None:
        mount_storage_routes(r, disk, prefix="/storage", max_upload_bytes=12)

    app = App(Options(routes=Routes(api=_routes, api_prefix="")))
    signed = disk.temporary_upload_url("up.bin", timedelta(minutes=5), content_type="text/plain")

    class _ChunkedStream(httpx2.AsyncByteStream):
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = chunks

        async def __aiter__(self) -> AsyncIterator[bytes]:
            for chunk in self._chunks:
                yield chunk

    async with TestClient(app) as client:
        ok = await client.put(
            signed.url,
            content=_ChunkedStream([b"123456", b"789012"]),
            headers={"Content-Type": "text/plain"},
        )
        assert ok.status_code == 204
        assert await disk.get("up.bin") == b"123456789012"

        too_big = await client.put(
            signed.url,
            content=_ChunkedStream([b"123456", b"7890123"]),
            headers={"Content-Type": "text/plain"},
        )
        assert too_big.status_code == 413

        bad_cl = await client.put(
            signed.url,
            content=b"hi",
            headers={"Content-Type": "text/plain", "Content-Length": "not-an-int"},
        )
        assert bad_cl.status_code == 400

        precheck_413 = await client.put(
            signed.url,
            content=b"x" * 20,
            headers={"Content-Type": "text/plain", "Content-Length": "20"},
        )
        assert precheck_413.status_code == 413

    # Tightening max_upload_bytes never raises a smaller kernel max_bytes cap.
    async def _recv() -> dict[str, Any]:
        return {"type": "http.request", "body": b"abcdef", "more_body": False}

    bounded = BoundedReceive(_recv, max_bytes=4)
    req = Request(
        {"type": "http", "method": "PUT", "path": "/storage/x"},
        bounded,
        headers=Headers({}),
        ip="127.0.0.1",
        is_secure=False,
        host="localhost",
    )
    with pytest.raises(PayloadTooLargeError):
        await anext(req.stream_limited(100).__aiter__())
    assert bounded.max_bytes == 4


async def test_shared_immutable_mime_map_between_static_view_and_vite(tmp_path: Path) -> None:
    from karu.storage import routes as storage_routes
    from karu.web._mime import SANDBOX_CSP

    assert isinstance(STATIC_MIME_TYPES, MappingProxyType)
    assert isinstance(UNSANDBOXED_STATIC_EXTS, frozenset)
    assert storage_routes.SANDBOX_CSP is SANDBOX_CSP
    assert web_static.STATIC_MIME_TYPES is STATIC_MIME_TYPES
    assert web_static.UNSANDBOXED_STATIC_EXTS is UNSANDBOXED_STATIC_EXTS
    assert view_assets.STATIC_MIME_TYPES is STATIC_MIME_TYPES
    assert view_assets.UNSANDBOXED_STATIC_EXTS is UNSANDBOXED_STATIC_EXTS
    assert not hasattr(vite_assets, "_MIME_TYPES")
    assert not hasattr(vite_assets, "_UNSANDBOXED_EXTS")
    with pytest.raises(TypeError):
        dict_like: Any = STATIC_MIME_TYPES
        dict_like[".evil"] = "text/plain"

    pub = tmp_path / "public"
    (pub / "fonts").mkdir(parents=True)
    (pub / "fonts" / "legacy.eot").write_bytes(b"font")
    (pub / "fonts" / "page.html").write_text("<h1>x</h1>", encoding="utf-8")
    (pub / "fonts" / "icon.svg").write_text("<svg/>", encoding="utf-8")

    vendor = view_assets.VendorAssets()
    vendor.register("ui", pub / "fonts")
    eot_vendor = vendor.serve_response("ui", "legacy.eot")
    assert eot_vendor.media_type == "application/vnd.ms-fontobject"
    assert "content-security-policy" not in eot_vendor.headers
    html_vendor = vendor.serve_response("ui", "page.html")
    assert html_vendor.media_type == "text/html; charset=utf-8"
    assert html_vendor.headers["content-security-policy"] == "sandbox; default-src 'none'"

    handler = public_asset_handler(pub, allow_prefixes=("fonts/",))
    req_eot = Request(
        {"type": "http", "method": "GET", "path": "/fonts/legacy.eot"},
        BoundedReceive(lambda: asyncio.sleep(0, result={}), max_bytes=16),
        headers=Headers({}),
        ip="127.0.0.1",
        is_secure=False,
        host="localhost",
    )
    req_eot._path_params = {"path": "fonts/legacy.eot"}
    resp_eot = await handler(req_eot)
    assert resp_eot.media_type == "application/vnd.ms-fontobject"
    assert "content-security-policy" not in resp_eot.headers

    req_svg = Request(
        {"type": "http", "method": "GET", "path": "/fonts/icon.svg"},
        BoundedReceive(lambda: asyncio.sleep(0, result={}), max_bytes=16),
        headers=Headers({}),
        ip="127.0.0.1",
        is_secure=False,
        host="localhost",
    )
    req_svg._path_params = {"path": "fonts/icon.svg"}
    resp_svg = await handler(req_svg)
    assert resp_svg.media_type == "image/svg+xml"
    assert resp_svg.headers["content-security-policy"] == "sandbox; default-src 'none'"


@model.dataclass(table="i22_items")
class _Item(model.Model):
    mid_id: int
    label: str
    id: Annotated[int | None, model.pk()] = None


@model.dataclass(table="i22_mids")
class _Mid(model.Model):
    parent_id: int
    id: Annotated[int | None, model.pk()] = None
    deleted_at: Annotated[str | None, model.soft_delete_col()] = None


@model.dataclass(table="i22_parents")
class _Parent(model.Model):
    name: str
    id: Annotated[int | None, model.pk()] = None
    items: Annotated[
        list[_Item] | None,
        model.HasManyThrough(
            target=_Item,
            through=_Mid,
            first_key="parent_id",
            second_key="mid_id",
            local_key="id",
            second_local_key="id",
        ),
    ] = None


async def test_model_soft_delete_and_annotation_helpers_consolidated() -> None:
    assert model_columns.unwrap_annotated is model_helpers.unwrap_annotated
    assert model_columns.contains_wrapper is model_helpers.contains_wrapper
    assert model_columns.strip_optional is model_helpers.strip_optional
    assert model_helpers.strip_optional(int | None) is int
    assert model_helpers.soft_delete_column(model.model_spec(_Mid)) == "deleted_at"
    assert model_helpers.soft_delete_column(model.model_spec(_Item)) is None

    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        schema = Schema(db)
        await schema.create("i22_parents", lambda t: (t.id(), t.string("name")))
        await schema.create(
            "i22_mids",
            lambda t: (t.id(), t.integer("parent_id"), t.string("deleted_at").nullable()),
        )
        await schema.create("i22_items", lambda t: (t.id(), t.integer("mid_id"), t.string("label")))
        await db.table("i22_parents").insert({"id": 1, "name": "P1"})
        await db.table("i22_parents").insert({"id": 2, "name": "P2"})
        await db.table("i22_mids").insert({"id": 10, "parent_id": 1, "deleted_at": None})
        await db.table("i22_mids").insert({"id": 11, "parent_id": 1, "deleted_at": "2026-01-01"})
        await db.table("i22_mids").insert({"id": 12, "parent_id": 2, "deleted_at": "2026-01-01"})
        await db.table("i22_items").insert({"id": 100, "mid_id": 10, "label": "live"})
        await db.table("i22_items").insert({"id": 101, "mid_id": 11, "label": "trashed-mid"})
        await db.table("i22_items").insert({"id": 102, "mid_id": 12, "label": "trashed-only"})

        assert await model.query(_Mid, db=db).count() == 1
        assert await model.query(_Mid, db=db).only_trashed().count() == 2
        assert await model.query(_Mid, db=db).with_trashed().count() == 3

        parents = (
            await model.query(_Parent, db=db)
            .order_by("id")
            .with_("items")
            .with_count("items")
            .get()
        )
        assert parents[0].items is not None
        assert [item.label for item in parents[0].items] == ["live"]
        assert parents[0]._karu_aggregates["items_count"] == 1
        assert parents[1].items == []
        assert parents[1]._karu_aggregates["items_count"] == 0
        assert await model.query(_Parent, db=db).has("items").count() == 1
        rel_items = await model.related(parents[0], relation="items", db=db).get()
        assert [item.label for item in rel_items] == ["live"]
    finally:
        await db.close()


async def _send_asset(resp: Response, method: str = "GET", **headers: str) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def _send(msg: dict[str, Any]) -> None:
        sent.append(msg)

    async def _recv() -> dict[str, Any]:
        await asyncio.sleep(0)
        return {"type": "http.request", "body": b"", "more_body": False}

    raw = [(k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()]
    scope = {"type": "http", "method": method, "asgi": {"spec_version": "2.4"}, "headers": raw}
    assert await send_file(scope, _recv, _send, resp) == sent[0]["status"]
    return sent


async def test_send_file_range_head_and_header_overrides(tmp_path: Path) -> None:
    asset = tmp_path / "hello.txt"
    asset.write_text("0123456789", encoding="utf-8")

    ranged = await _send_asset(file(asset), range="bytes=2-5")
    assert ranged[0]["status"] == 206
    assert b"".join(m["body"] for m in ranged[1:]) == b"2345"

    head = await _send_asset(file(asset), "HEAD")
    assert head[0]["status"] == 200
    assert b"".join(m["body"] for m in head[1:]) == b""

    # Headers set on the response win over the ones FileResponse computes.
    own = file(asset, headers={"Content-Type": "text/x-own", "ETag": '"mine"'})
    first = await _send_asset(own)
    sent_headers = [(k.lower(), v) for k, v in first[0]["headers"]]
    assert [v for k, v in sent_headers if k == b"content-type"] == [b"text/x-own"]
    assert [v for k, v in sent_headers if k == b"etag"] == [b'"mine"']
    cached = await _send_asset(own, if_none_match='W/"mine"')
    assert cached[0]["status"] == 304
    assert b"last-modified" in dict(cached[0]["headers"])
    assert (await _send_asset(own, if_none_match='"other"'))[0]["status"] == 200


@pytest.mark.parametrize("bad_title", ["", "   ", None])
async def test_starter_notes_empty_title_message(tmp_path: Path, bad_title: str | None) -> None:
    opts = create_options(
        env=read_testing_env(
            {
                "APP_NAME": "Karu Starter",
                "APP_KEY": generate_key(),
                "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'notes.db'}",
                "SESSION_SECURE_COOKIE": "false",
            }
        )
    )
    async with TestClient(opts) as client:
        assert (await client.command().run("migrate")).exit_code == 0
        version = client.app.inertia.version()
        page = await client.get(
            "/notes", headers={"X-Inertia": "true", "X-Inertia-Version": version}
        )
        csrf = page.assert_inertia("Notes").page["props"]["csrf_token"]
        post = await client.post(
            "/notes",
            headers={
                "X-CSRF-TOKEN": csrf,
                "X-Inertia": "true",
                "X-Inertia-Version": version,
                "Referer": "http://localhost/notes",
            },
            json={"title": bad_title, "body": "Body"},
            follow_redirects=False,
        )
        post.assert_status(303)
        after = await client.get(
            "/notes", headers={"X-Inertia": "true", "X-Inertia-Version": version}
        )
        assert after.assert_inertia("Notes").props["errors"]["title"] == ["Title is required."]


async def test_test_client_blocks_cross_domain_max_age_zero_and_past_expires() -> None:
    def routes(r: Router) -> None:
        async def login_other(_req: Request) -> Response:
            resp = text("ok")
            resp.headers.append("Set-Cookie", "sid=live; Domain=other.example; Path=/")
            resp.headers.append("Set-Cookie", "tok=live; Domain=other.example; Path=/")
            resp.headers.append("Set-Cookie", "host_only=live; Path=/")
            return resp

        async def evil_max_age(_req: Request) -> Response:
            return text("ok").with_header(
                "Set-Cookie", "sid=x; Domain=other.example; Max-Age=0; Path=/"
            )

        async def evil_expires(_req: Request) -> Response:
            return text("ok").with_header(
                "Set-Cookie",
                "tok=x; Domain=other.example; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Path=/",
            )

        async def evil_dup(_req: Request) -> Response:
            return text("ok").with_header(
                "Set-Cookie",
                "sid=x; Domain=other.example; Domain=app.example; Max-Age=0; Path=/",
            )

        async def evil_redirect(_req: Request) -> Response:
            return Response(
                status=302,
                headers=MutableHeaders({"Location": "http://other.example/echo"}),
            ).with_header("Set-Cookie", "sid=x; Domain=other.example; Max-Age=0; Path=/")

        async def clear_parent(_req: Request) -> Response:
            return text("ok").with_header(
                "Set-Cookie", "tok=gone; Domain=other.example; Max-Age=0; Path=/"
            )

        async def clear_host(_req: Request) -> Response:
            return text("ok").with_header("Set-Cookie", "host_only=gone; Max-Age=0; Path=/")

        async def clear_self(_req: Request) -> Response:
            return text("ok").with_header(
                "Set-Cookie", "sid=gone; Domain=other.example; Max-Age=0; Path=/"
            )

        async def echo(req: Request) -> Response:
            return text(req.headers.get("cookie", ""))

        r.get("/login", login_other)
        r.get("/evil-max-age", evil_max_age)
        r.get("/evil-expires", evil_expires)
        r.get("/evil-dup", evil_dup)
        r.get("/evil-redirect", evil_redirect)
        r.get("/clear-parent", clear_parent)
        r.get("/clear-host", clear_host)
        r.get("/clear-self", clear_self)
        r.get("/echo", echo)

    async with TestClient(Options(routes=Routes(bare=routes)), base_url="http://app.example") as c:
        assert isinstance(c._require_http().cookies.jar, ScopedCookieJar)
        await c.get("http://other.example/login")

        bad1 = await c.get("http://app.example/evil-max-age")
        assert "Domain=other.example" in bad1.headers["set-cookie"]
        await c.get("http://app.example/evil-expires")
        await c.get("http://app.example/evil-dup")
        redir = await c.get("http://app.example/evil-redirect", follow_redirects=True)
        assert (
            "sid=live" in redir.text and "tok=live" in redir.text and "host_only=live" in redir.text
        )

        # Valid host-only, parent-domain, and same-host deletions continue to work.
        await c.get("http://other.example/clear-host")
        after_host = (await c.get("http://other.example/echo")).text
        assert (
            "host_only=" not in after_host and "sid=live" in after_host and "tok=live" in after_host
        )

        await c.get("http://sub.other.example/clear-parent")
        after_parent = (await c.get("http://other.example/echo")).text
        assert "tok=" not in after_parent and "sid=live" in after_parent

        await c.get("http://other.example/clear-self")
        after_self = (await c.get("http://other.example/echo")).text
        assert "sid=" not in after_self
