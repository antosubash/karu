"""Regression tests for Round-3 karu-vault-files DX fixes (VAULT-001..005, 009)."""

from __future__ import annotations

import builtins
import logging
import os
import sys
import types
import uuid
from collections.abc import AsyncIterable, AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import urlsplit

import pytest

from karu import App, Options, Routes
from karu._internal.clock import FrozenClock
from karu._internal.errors import (
    ExpiredSignatureError as CoreExpiredSignatureError,
)
from karu._internal.errors import (
    InvalidSignatureError as CoreInvalidSignatureError,
)
from karu._internal.errors import KaruError
from karu._internal.json import SecretStr
from karu._internal.scope import enter_unit
from karu.auth import SessionGuard, via
from karu.config import read_testing_env
from karu.crypt import Encrypter, generate_key
from karu.routing import Router
from karu.session import EncryptCookies, MemorySessionStore, StartSession
from karu.storage import (
    Disk,
    ExpiredSignatureError,
    InvalidSignatureError,
    LocalDisk,
    MemoryDisk,
    Metadata,
    S3Config,
    S3Disk,
    SignedRequest,
    StorageError,
    StorageForbiddenError,
    mount_storage_routes,
)
from karu.storage.signing import sign_storage_request, verify_storage_request
from karu.testing import StorageFake, TestClient
from karu.view import ViewEngine, vendor_asset, view
from karu.web import Request, Response
from karu.web import json as json_response


def _s3_disk_from_env(*, force_path_style: bool | None = None) -> tuple[S3Disk, str] | None:
    endpoint = os.environ.get("KARU_TEST_S3_ENDPOINT")
    access_key = os.environ.get("KARU_TEST_S3_ACCESS_KEY")
    secret_key = os.environ.get("KARU_TEST_S3_SECRET_KEY")
    bucket = os.environ.get("KARU_TEST_S3_BUCKET")
    if not (endpoint and access_key and secret_key and bucket):
        return None
    prefix = f"vault-dx-{uuid.uuid4().hex[:10]}"
    cfg = S3Config(
        bucket=bucket,
        endpoint=endpoint,
        access_key_id=access_key,
        secret_access_key=SecretStr(secret_key),
        prefix=prefix,
        allow_http=endpoint.startswith("http://"),
        force_path_style=force_path_style,
    )
    return S3Disk(cfg), prefix


def _make_encrypter() -> Encrypter:
    return Encrypter(generate_key())


_PREFIX_CASES = (
    "",
    "alpha/",
    "alpha",
    "alpha/f",
    "alpha/file.txt",
    "alpha/sub/",
    "alpha/sub",
    "alpha2",
    "alpha2/",
    "root",
    "root.txt",
    "missing",
    "missing/",
)

_FIXTURE_KEYS = (
    "alpha/file.txt",
    "alpha/file.txt.bak",
    "alpha/sub/nested.txt",
    "alpha2/file.txt",
    "root.txt",
    "root2.txt",
)


# ---------------------------------------------------------------------------
# VAULT-001: Disk.list(prefix) parity across MemoryDisk, LocalDisk, S3Disk, StorageFake
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_vault001_list_prefix_parity_memory_local_and_fake(tmp_path: Path) -> None:
    mem = MemoryDisk()
    local = LocalDisk(tmp_path / "local")
    fake = StorageFake()
    for disk in (mem, local, fake):
        for key in _FIXTURE_KEYS:
            await disk.put(key, b"payload")

    for prefix in _PREFIX_CASES:
        expected = await local.list(prefix)
        assert await mem.list(prefix) == expected, f"MemoryDisk mismatch for {prefix!r}"
        assert await fake.list(prefix) == expected, f"StorageFake mismatch for {prefix!r}"
        fake.assert_count(len(expected), prefix)

    assert await mem.list("alpha/") == [
        "alpha/file.txt",
        "alpha/file.txt.bak",
        "alpha/sub/nested.txt",
    ]
    assert await mem.list("alpha") == [
        "alpha/file.txt",
        "alpha/file.txt.bak",
        "alpha/sub/nested.txt",
    ]
    assert await mem.list("alpha/f") == ["alpha/file.txt", "alpha/file.txt.bak"]
    assert await mem.list("alpha/file.txt") == ["alpha/file.txt"]
    assert await mem.list("root") == ["root.txt", "root2.txt"]

    # After removing alpha/*, listing "alpha" or "alpha/" must NOT leak "alpha2/file.txt".
    for disk in (mem, local, fake):
        for key in ("alpha/file.txt", "alpha/file.txt.bak", "alpha/sub/nested.txt"):
            await disk.delete(key)
        assert await disk.list("alpha") == []
        assert await disk.list("alpha/") == []
    fake.assert_count(0, "alpha")
    fake.assert_count(0, "alpha/")
    fake.assert_count(1, "alpha2/")


@pytest.mark.integration
@pytest.mark.asyncio
async def test_vault001_s3_list_prefix_parity_live_rustfs(tmp_path: Path) -> None:
    pair = _s3_disk_from_env(force_path_style=True)
    if pair is None:
        pytest.skip("KARU_TEST_S3_* env vars not set")
    s3, _prefix = pair
    mem = MemoryDisk()
    local = LocalDisk(tmp_path / "local")
    try:
        for disk in (mem, local, s3):
            for key in _FIXTURE_KEYS:
                await disk.put(key, b"payload")
        for prefix in _PREFIX_CASES:
            expected = await mem.list(prefix)
            assert await local.list(prefix) == expected, f"LocalDisk mismatch for {prefix!r}"
            assert await s3.list(prefix) == expected, f"S3Disk mismatch for {prefix!r}"

        for disk in (mem, local, s3):
            for key in ("alpha/file.txt", "alpha/file.txt.bak", "alpha/sub/nested.txt"):
                await disk.delete(key)
            assert await disk.list("alpha") == []
            assert await disk.list("alpha/") == []

        # Exact top-level file key when no directory of that name exists.
        await s3.put("alpha", b"leaf")
        await mem.put("alpha", b"leaf")
        assert await s3.list("alpha") == ["alpha"]
        assert await mem.list("alpha") == ["alpha"]
        assert await s3.list("alpha/") == []
    finally:
        for obj_key in await s3.list():
            await s3.delete(obj_key)
        assert await s3.list() == []


# ---------------------------------------------------------------------------
# VAULT-002: Storage signing exception hierarchy & ExpiredSignatureError
# ---------------------------------------------------------------------------


def test_vault002_storage_signing_errors_and_expiry() -> None:
    assert issubclass(InvalidSignatureError, StorageForbiddenError)
    assert issubclass(InvalidSignatureError, CoreInvalidSignatureError)
    assert InvalidSignatureError("bad").status_code == 403

    assert issubclass(ExpiredSignatureError, StorageForbiddenError)
    assert issubclass(ExpiredSignatureError, CoreExpiredSignatureError)
    assert ExpiredSignatureError("expired").status_code == 403

    enc = _make_encrypter()
    clock = FrozenClock(datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC))

    # Tampered signature raises storage InvalidSignatureError (subclass of both bases).
    valid = sign_storage_request(
        method="GET",
        path="docs/a.txt",
        expires_in=timedelta(minutes=5),
        encrypter=enc,
        clock=clock,
    )
    tampered_query = urlsplit(valid.url).query.replace("signature=", "signature=dead")
    with pytest.raises(InvalidSignatureError) as bad_exc:
        verify_storage_request(
            method="GET",
            path="docs/a.txt",
            raw_query=tampered_query,
            encrypter=enc,
            clock=clock,
        )
    assert isinstance(bad_exc.value, StorageForbiddenError)
    assert isinstance(bad_exc.value, CoreInvalidSignatureError)

    # Expired signature raises ExpiredSignatureError (subclass of both bases).
    expired = sign_storage_request(
        method="GET",
        path="docs/a.txt",
        expires_in=timedelta(seconds=-5),
        encrypter=enc,
        clock=clock,
    )
    with pytest.raises(ExpiredSignatureError) as exp_exc:
        verify_storage_request(
            method="GET",
            path="docs/a.txt",
            raw_query=urlsplit(expired.url).query,
            encrypter=enc,
            clock=clock,
        )
    assert isinstance(exp_exc.value, StorageForbiddenError)
    assert isinstance(exp_exc.value, CoreExpiredSignatureError)


# ---------------------------------------------------------------------------
# VAULT-003: view()/vendor_asset() propagate AttributeError + register_filter
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_vault003_view_propagates_attribute_error_and_register_filter(
    tmp_path: Path,
) -> None:
    (tmp_path / "home.html").write_text("{{ 2048 | human_bytes }}", encoding="utf-8")

    # 1. AttributeError inside configure_views must propagate (never masked as KaruError).
    def broken_configure(engine: ViewEngine) -> None:
        cast("Any", engine).does_not_exist_method("x")

    broken_app = App(
        Options(
            env=read_testing_env({"APP_KEY": generate_key()}),
            views_path=str(tmp_path),
            configure_views=broken_configure,
        )
    )
    async with enter_unit(broken_app):
        with pytest.raises(AttributeError, match="does_not_exist_method"):
            view("home")

    # 2. AttributeError inside vendor_assets property also propagates.
    class BrokenAssetsApp:
        @property
        def vendor_assets(self) -> Any:
            raise AttributeError("inner_asset_bug")

    async with enter_unit(BrokenAssetsApp()):
        with pytest.raises(AttributeError, match="inner_asset_bug"):
            vendor_asset("ui", "app.css")

    # 3. Missing attributes still raise KaruError cleanly.
    async with enter_unit(SimpleNamespace()):
        with pytest.raises(KaruError, match="ViewEngine"):
            view("home")
        with pytest.raises(KaruError, match="VendorAssets"):
            vendor_asset("ui", "app.css")

    # 4. ViewEngine.register_filter() works inside configure_views and view().
    good_app = App(
        Options(
            env=read_testing_env({"APP_KEY": generate_key()}),
            views_path=str(tmp_path),
            configure_views=lambda e: e.register_filter("human_bytes", lambda n: f"{n // 1024}KB"),
        )
    )
    async with enter_unit(good_app):
        resp = view("home")
        assert resp.body == b"2KB"


# ---------------------------------------------------------------------------
# VAULT-004: ViaGuard.or_session() warns when r.session is None
# ---------------------------------------------------------------------------


class _DummyUsers:
    async def find_by_id(self, user_id: int | str) -> Any | None:
        del user_id
        return None

    async def find_by_email(self, email: str) -> Any | None:
        del email
        return None

    async def find_by_remember_token(self, user_id: int | str, raw_token: str) -> Any | None:
        del user_id, raw_token
        return None

    async def update_remember_token(self, user: Any, raw_token: str | None) -> None:
        del user, raw_token

    async def update_password(self, user: Any, hashed_password: str) -> None:
        del user, hashed_password


@pytest.mark.asyncio
async def test_vault004_via_or_session_warns_when_session_missing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    guard = SessionGuard(_DummyUsers(), session_store=MemorySessionStore())

    def resolve_token(r: Request) -> dict[str, str] | None:
        return {"id": "tok"} if r.bearer_token() == "good" else None

    async def whoami(r: Request) -> Response:
        return json_response({"user": r.user()})

    def api(router: Router) -> None:
        router.middleware(via(resolve_token).or_session(guard)).group(
            lambda g: g.get("/no-session", whoami)
        )
        router.middleware(
            EncryptCookies(),
            StartSession(MemorySessionStore()),
            via(resolve_token).or_session(guard),
        ).group(lambda g: g.get("/with-session", whoami))

    opts = Options(
        env=read_testing_env({"APP_KEY": generate_key(), "SESSION_SECURE_COOKIE": "false"}),
        routes=Routes(api=api),
    )
    async with TestClient(opts) as client:
        with caplog.at_level(logging.WARNING, logger="karu.auth"):
            res = await client.get("/api/no-session")
        assert res.status_code == 401
        assert any(
            "EncryptCookies()" in rec.message and "StartSession()" in rec.message
            for rec in caplog.records
        )

        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="karu.auth"):
            ok = await client.get("/api/no-session", headers={"Authorization": "Bearer good"})
        assert ok.status_code == 200
        assert ok.json() == {"user": {"id": "tok"}}
        assert not caplog.records

        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="karu.auth"):
            with_sess = await client.get("/api/with-session")
        assert with_sess.status_code == 401
        assert not caplog.records


# ---------------------------------------------------------------------------
# VAULT-005: mount_storage_routes() lazy disk name + streaming put_stream()
# ---------------------------------------------------------------------------


class _SpyDisk:
    """MemoryDisk wrapper asserting streaming uploads use put_stream() instead of put()."""

    def __init__(self, inner: MemoryDisk) -> None:
        self._inner = inner
        self.public = inner.public
        self.put_calls = 0
        self.put_stream_calls = 0
        self.received_chunks: list[bytes] = []

    async def get(self, path: str) -> bytes:
        return await self._inner.get(path)

    def get_stream(self, path: str, *, chunk_size: int = 65536) -> AsyncIterator[bytes]:
        return self._inner.get_stream(path, chunk_size=chunk_size)

    async def put(self, path: str, data: bytes | str, *, content_type: str | None = None) -> None:
        self.put_calls += 1
        await self._inner.put(path, data, content_type=content_type)

    async def put_stream(
        self,
        path: str,
        chunks: AsyncIterable[bytes],
        *,
        content_type: str | None = None,
    ) -> None:
        self.put_stream_calls += 1
        collected: list[bytes] = []
        async for chunk in chunks:
            collected.append(chunk)
        self.received_chunks.extend(collected)

        async def _replay() -> AsyncIterator[bytes]:
            for item in collected:
                yield item

        await self._inner.put_stream(path, _replay(), content_type=content_type)

    async def exists(self, path: str) -> bool:
        return await self._inner.exists(path)

    async def delete(self, path: str) -> None:
        await self._inner.delete(path)

    async def copy(self, src: str, dst: str) -> None:
        await self._inner.copy(src, dst)

    async def move(self, src: str, dst: str) -> None:
        await self._inner.move(src, dst)

    async def stat(self, path: str) -> Metadata:
        return await self._inner.stat(path)

    async def list(self, prefix: str = "") -> builtins.list[str]:
        return await self._inner.list(prefix)

    def url(self, path: str) -> str:
        return self._inner.url(path)

    def temporary_url(
        self, path: str, expires_in: timedelta, *, filename: str | None = None
    ) -> SignedRequest:
        return self._inner.temporary_url(path, expires_in, filename=filename)

    def temporary_upload_url(
        self, path: str, expires_in: timedelta, *, content_type: str | None = None
    ) -> SignedRequest:
        return self._inner.temporary_upload_url(path, expires_in, content_type=content_type)

    def verify_signed_request(
        self,
        method: str,
        path: str,
        raw_query: str | bytes,
        *,
        content_type: str | None = None,
    ) -> Any:
        return self._inner.verify_signed_request(method, path, raw_query, content_type=content_type)


@pytest.mark.asyncio
async def test_vault005_mount_storage_routes_lazy_disk_name_and_fake() -> None:
    enc = _make_encrypter()
    clock = FrozenClock(datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC))
    real_disk = MemoryDisk(public=False, encrypter=enc, clock=clock)

    with pytest.raises(StorageError):
        mount_storage_routes(Router(), "   ")

    def routes(router: Router) -> None:
        mount_storage_routes(router, "local", prefix="/storage")

    app = App(
        Options(
            env=read_testing_env({"APP_KEY": generate_key()}),
            routes=Routes(api=routes, api_prefix=""),
        )
    )
    app.storage.register("local", real_disk, default=True)

    # Swapping via app.storage.fake("local") must redirect /storage/* to the fake disk.
    fake = app.storage.fake("local")
    async with TestClient(app) as client:
        put_req = fake.temporary_upload_url(
            "docs/note.txt", timedelta(minutes=5), content_type="text/plain"
        )
        put_res = await client.put(
            put_req.url, content=b"from-fake", headers={"Content-Type": "text/plain"}
        )
        assert put_res.status_code == 204
        fake.assert_exists("docs/note.txt")
        fake.assert_content("docs/note.txt", b"from-fake")
        assert not await real_disk.exists("docs/note.txt")

        get_req = fake.temporary_url("docs/note.txt", timedelta(minutes=5))
        get_res = await client.get(get_req.url)
        assert get_res.status_code == 200
        assert get_res.content == b"from-fake"


@pytest.mark.asyncio
async def test_vault005_mount_storage_routes_streams_uploads() -> None:
    enc = _make_encrypter()
    clock = FrozenClock(datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC))
    spy = _SpyDisk(MemoryDisk(public=False, encrypter=enc, clock=clock))
    assert isinstance(spy, Disk)

    def routes(router: Router) -> None:
        mount_storage_routes(router, spy, prefix="/storage", max_upload_bytes=16)

    app = App(
        Options(
            env=read_testing_env({"APP_KEY": generate_key()}),
            routes=Routes(api=routes, api_prefix=""),
        )
    )

    async def _chunked(parts: list[bytes]) -> AsyncIterator[bytes]:
        for part in parts:
            yield part

    async with TestClient(app) as client:
        put_req = spy.temporary_upload_url(
            "streamed/a.bin", timedelta(minutes=5), content_type="application/octet-stream"
        )
        # Multi-chunk upload without Content-Length streams through put_stream().
        ok = await client.put(
            put_req.url,
            content=_chunked([b"hello-", b"stream"]),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert ok.status_code == 204
        assert spy.put_calls == 0
        assert spy.put_stream_calls == 1
        assert spy.received_chunks == [b"hello-", b"stream"]
        assert await spy.get("streamed/a.bin") == b"hello-stream"

        # Empty upload succeeds cleanly.
        empty_req = spy.temporary_upload_url(
            "streamed/empty.bin", timedelta(minutes=5), content_type="application/octet-stream"
        )
        empty = await client.put(
            empty_req.url,
            content=b"",
            headers={"Content-Type": "application/octet-stream"},
        )
        assert empty.status_code == 204
        assert await spy.get("streamed/empty.bin") == b""

        # Declared Content-Length over limit rejects before calling put_stream().
        calls_before = spy.put_stream_calls
        too_big_cl = await client.put(
            put_req.url,
            content=b"x" * 32,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert too_big_cl.status_code == 413
        assert spy.put_stream_calls == calls_before

        # Chunked upload over limit without Content-Length aborts cleanly with 413.
        big_req = spy.temporary_upload_url(
            "streamed/big.bin", timedelta(minutes=5), content_type="application/octet-stream"
        )
        too_big_stream = await client.put(
            big_req.url,
            content=_chunked([b"1234567890", b"1234567890"]),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert too_big_stream.status_code == 413
        assert not await spy.exists("streamed/big.bin")


@pytest.mark.asyncio
async def test_vault005_named_private_s3_disk_rejected_at_request_time() -> None:
    def routes(router: Router) -> None:
        mount_storage_routes(router, "priv_s3", prefix="/storage")

    app = App(
        Options(
            env=read_testing_env({"APP_KEY": generate_key()}),
            routes=Routes(api=routes, api_prefix=""),
        )
    )
    app.storage.register(
        "priv_s3",
        S3Disk(S3Config(bucket="demo", endpoint="http://127.0.0.1:9000", allow_http=True)),
    )
    async with TestClient(app) as client:
        res = await client.get("/storage/file.txt")
        assert res.status_code == 500


# ---------------------------------------------------------------------------
# VAULT-009: S3Config.force_path_style -> obstore virtual_hosted_style_request
# ---------------------------------------------------------------------------


def test_vault009_s3_config_force_path_style(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict[str, Any]] = []

    class _FakeS3Store:
        def __init__(self, *, bucket: str, config: dict[str, Any], client_options: Any) -> None:
            del bucket, client_options
            captured.append(dict(config))

    fake_store_mod = types.SimpleNamespace(S3Store=_FakeS3Store)
    fake_obstore = types.SimpleNamespace(store=fake_store_mod)
    monkeypatch.setitem(sys.modules, "obstore", fake_obstore)

    S3Disk(S3Config(bucket="b", endpoint="http://s3.local:9000", allow_http=True))._ensure_store()
    S3Disk(
        S3Config(
            bucket="b",
            endpoint="http://s3.local:9000",
            allow_http=True,
            force_path_style=True,
        )
    )._ensure_store()
    S3Disk(
        S3Config(
            bucket="b",
            endpoint="http://s3.local:9000",
            allow_http=True,
            force_path_style=False,
        )
    )._ensure_store()

    assert "virtual_hosted_style_request" not in captured[0]
    assert captured[1]["virtual_hosted_style_request"] is False
    assert captured[2]["virtual_hosted_style_request"] is True


@pytest.mark.integration
@pytest.mark.asyncio
async def test_vault009_force_path_style_live_rustfs() -> None:
    pair = _s3_disk_from_env(force_path_style=True)
    if pair is None:
        pytest.skip("KARU_TEST_S3_* env vars not set")
    s3, _prefix = pair
    try:
        await s3.put("probe/hello.txt", b"path-style-ok", content_type="text/plain")
        assert await s3.get("probe/hello.txt") == b"path-style-ok"
    finally:
        for obj_key in await s3.list():
            await s3.delete(obj_key)
        assert await s3.list() == []
