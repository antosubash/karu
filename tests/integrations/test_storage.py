"""Tests for karu.storage: contract suite, symlink safety, S3 RustFS, and hardened routes."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx2
import pytest

from karu import App, Options, Routes
from karu._internal.clock import FrozenClock
from karu._internal.json import SecretStr
from karu.crypt.encrypter import Encrypter, generate_key
from karu.routing import Router
from karu.storage import (
    NOSNIFF_VALUE,
    SANDBOX_CSP,
    Disk,
    LocalDisk,
    MemoryDisk,
    PathTraversalError,
    S3Config,
    S3Disk,
    StorageError,
    StorageManager,
    disk_download,
    disk_file,
    mount_storage_routes,
    safe_content_disposition,
)
from karu.testing import StorageFake, TestClient
from karu.testing.contracts import contract_disk_operations
from karu.web.request import Request
from karu.web.response import Response

_TRAVERSAL_PATHS = [
    "",
    ".",
    "..",
    "../secret",
    "docs/../../secret",
    "/etc/passwd",
    "a\\b",
    "a\x00b",
    "a//b",
    "docs/",
    "a\nb",
]


def _make_encrypter() -> tuple[Encrypter, str]:
    key = generate_key()
    return Encrypter(key), key


def _replace_query(url: str, pairs: list[tuple[str, str]]) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(pairs), parts.fragment))


def _s3_disk_from_env() -> tuple[S3Disk, str] | None:
    endpoint = os.environ.get("KARU_TEST_S3_ENDPOINT")
    access_key = os.environ.get("KARU_TEST_S3_ACCESS_KEY")
    secret_key = os.environ.get("KARU_TEST_S3_SECRET_KEY")
    bucket = os.environ.get("KARU_TEST_S3_BUCKET")
    if not (endpoint and access_key and secret_key and bucket):
        return None
    prefix = f"t-{uuid.uuid4().hex[:10]}"
    cfg = S3Config(
        bucket=bucket,
        endpoint=endpoint,
        access_key_id=access_key,
        secret_access_key=SecretStr(secret_key),
        prefix=prefix,
        allow_http=endpoint.startswith("http://"),
    )
    return S3Disk(cfg), prefix


def _make_app(disk: Disk, *, max_upload_bytes: int = 50 * 1024 * 1024) -> App:
    def _register(router: Router) -> None:
        mount_storage_routes(router, disk, prefix="/storage", max_upload_bytes=max_upload_bytes)

        async def _serve_file(req: Request) -> Response:
            return await disk_file(disk, req.path_value("name"))

        async def _serve_download(req: Request) -> Response:
            return await disk_download(disk, req.path_value("name"), filename='evil\r\n"report.pdf')

        router.get("/direct/file/{name:path}", _serve_file)
        router.get("/direct/download/{name:path}", _serve_download)

    return App(Options(routes=Routes(api=_register, api_prefix="")))


@pytest.mark.asyncio
async def test_memory_and_local_contract_suite(tmp_path: Path) -> None:
    mem = MemoryDisk()
    local = LocalDisk(tmp_path / "disk")
    assert isinstance(mem, Disk)
    assert isinstance(local, Disk)
    await contract_disk_operations(mem)
    await contract_disk_operations(local)
    assert not any(p.name.startswith(".karu-tmp-") for p in (tmp_path / "disk").rglob("*"))


@pytest.mark.asyncio
async def test_local_symlink_escape_rejected(tmp_path: Path) -> None:
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    secret_file = outside_dir / "secret.txt"
    secret_file.write_bytes(b"TOP-SECRET")

    disk_root = tmp_path / "root"
    disk_root.mkdir()
    (disk_root / "safe.txt").write_bytes(b"safe-data")

    file_link = disk_root / "evil_file.txt"
    file_link.symlink_to(secret_file)
    dir_link = disk_root / "evil_dir"
    dir_link.symlink_to(outside_dir)

    disk = LocalDisk(disk_root)

    # Every operation must refuse both file symlink and directory symlink hops.
    for target in ("evil_file.txt", "evil_dir/secret.txt"):
        with pytest.raises(PathTraversalError):
            await disk.get(target)
        with pytest.raises(PathTraversalError):
            async for _ in disk.get_stream(target):
                pass
        with pytest.raises(PathTraversalError):
            await disk.put(target, b"OVERWRITTEN")
        with pytest.raises(PathTraversalError):
            await disk.stat(target)
        with pytest.raises(PathTraversalError):
            await disk.delete(target)
        with pytest.raises(PathTraversalError):
            await disk.copy(target, "stolen.txt")
        with pytest.raises(PathTraversalError):
            await disk.copy("safe.txt", target)
        with pytest.raises(PathTraversalError):
            await disk.move(target, "stolen.txt")
        with pytest.raises(PathTraversalError):
            await disk.move("safe.txt", target)

    with pytest.raises(PathTraversalError):
        await disk.list("evil_dir")
    with pytest.raises(PathTraversalError):
        await disk.list("evil_dir/")

    # Listing root must skip symlinks and only return real regular files.
    assert await disk.list() == ["safe.txt"]
    assert secret_file.read_bytes() == b"TOP-SECRET"
    assert not (disk_root / "stolen.txt").exists()


@pytest.mark.asyncio
async def test_path_traversal_rejected_on_all_disks(tmp_path: Path) -> None:
    disks: list[Disk] = [MemoryDisk(), LocalDisk(tmp_path / "local")]
    s3_pair = _s3_disk_from_env()
    if s3_pair is not None:
        disks.append(s3_pair[0])

    for disk in disks:
        for bad in _TRAVERSAL_PATHS:
            with pytest.raises(PathTraversalError):
                await disk.get(bad)
            with pytest.raises(PathTraversalError):
                await disk.put(bad, b"x")
            with pytest.raises(PathTraversalError):
                await disk.stat(bad)
            with pytest.raises(PathTraversalError):
                await disk.delete(bad)


@pytest.mark.asyncio
async def test_storage_routes_security_and_signing(tmp_path: Path) -> None:
    enc, _ = _make_encrypter()
    clock = FrozenClock(datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC))

    # Public disk GET emits sandbox CSP + nosniff
    pub_disk = LocalDisk(tmp_path / "pub", public=True, encrypter=enc, clock=clock)
    await pub_disk.put("img/hello.html", "<h1>hi</h1>")
    pub_app = _make_app(pub_disk)
    async with TestClient(pub_app) as client:
        resp = await client.get("/storage/img/hello.html")
        assert resp.status_code == 200
        assert resp.headers["content-security-policy"] == SANDBOX_CSP
        assert resp.headers["x-content-type-options"] == NOSNIFF_VALUE
        assert resp.text == "<h1>hi</h1>"

        direct = await client.get("/direct/file/img/hello.html")
        assert direct.status_code == 200
        assert direct.headers["content-security-policy"] == SANDBOX_CSP
        assert direct.headers["x-content-type-options"] == NOSNIFF_VALUE

        dl = await client.get("/direct/download/img/hello.html")
        assert dl.status_code == 200
        assert dl.headers["content-security-policy"] == SANDBOX_CSP
        assert dl.headers["x-content-type-options"] == NOSNIFF_VALUE
        disp = dl.headers["content-disposition"]
        assert disp.startswith("attachment;")
        assert "\r" not in disp and "\n" not in disp and "evil" in disp

    # Private disk enforces signed GET/HEAD and signed PUT with Content-Type
    priv_disk = LocalDisk(tmp_path / "priv", public=False, encrypter=enc, clock=clock)
    await priv_disk.put("docs/secret.txt", b"classified")
    priv_app = _make_app(priv_disk, max_upload_bytes=16)

    async with TestClient(priv_app) as client:
        assert (await client.get("/storage/docs/secret.txt")).status_code == 403
        assert (await client.head("/storage/docs/secret.txt")).status_code == 403
        assert (await client.put("/storage/docs/up.txt", content=b"hi")).status_code == 403

        signed_get = priv_disk.temporary_url(
            "docs/secret.txt",
            timedelta(minutes=5),
            filename='bad\r\n"name.txt',
        )
        ok = await client.get(signed_get.url)
        assert ok.status_code == 200
        assert ok.content == b"classified"
        assert ok.headers["content-security-policy"] == SANDBOX_CSP
        assert ok.headers["x-content-type-options"] == NOSNIFF_VALUE
        assert "\r" not in ok.headers["content-disposition"]
        assert "\n" not in ok.headers["content-disposition"]
        assert ok.headers["content-disposition"].startswith("attachment;")

        head_ok = await client.head(signed_get.url)
        assert head_ok.status_code == 200
        assert head_ok.content == b""

        # Tampered filename query param -> 403
        pairs = parse_qsl(urlsplit(signed_get.url).query, keep_blank_values=True)
        tampered = [(k, "other.txt" if k == "filename" else v) for k, v in pairs]
        assert (await client.get(_replace_query(signed_get.url, tampered))).status_code == 403

        # Duplicate signature / expires / content_type query params -> 403
        dup_sig = [*pairs, ("signature", "deadbeef")]
        assert (await client.get(_replace_query(signed_get.url, dup_sig))).status_code == 403
        dup_exp = [*pairs, ("expires", "9999999999")]
        assert (await client.get(_replace_query(signed_get.url, dup_exp))).status_code == 403

        # Wrong HTTP method (GET signature used on PUT) -> 403
        assert (await client.put(signed_get.url, content=b"hack")).status_code == 403

        # Signed PUT matching Content-Type -> 204
        signed_put = priv_disk.temporary_upload_url(
            "docs/up.txt",
            timedelta(minutes=5),
            content_type="text/plain",
        )
        put_ok = await client.put(
            signed_put.url,
            content=b"hello-put",
            headers={"Content-Type": "text/plain"},
        )
        assert put_ok.status_code == 204
        assert await priv_disk.get("docs/up.txt") == b"hello-put"

        # Mismatched / missing Content-Type -> 403
        put_bad_ct = await client.put(
            signed_put.url,
            content=b"hello-put",
            headers={"Content-Type": "text/html"},
        )
        assert put_bad_ct.status_code == 403
        assert (await client.put(signed_put.url, content=b"hello-put")).status_code == 403

        # Duplicate content_type query param -> 403
        put_pairs = parse_qsl(urlsplit(signed_put.url).query, keep_blank_values=True)
        dup_ct = [*put_pairs, ("content_type", "text/html")]
        assert (
            await client.put(
                _replace_query(signed_put.url, dup_ct),
                content=b"x",
                headers={"Content-Type": "text/plain"},
            )
        ).status_code == 403

        # Upload exceeding max_upload_bytes -> 413
        too_big = await client.put(
            signed_put.url,
            content=b"x" * 64,
            headers={"Content-Type": "text/plain"},
        )
        assert too_big.status_code == 413

        # Expired signed GET & PUT -> 403
        clock.travel(timedelta(minutes=6))
        assert (await client.get(signed_get.url)).status_code == 403
        assert (
            await client.put(
                signed_put.url,
                content=b"late",
                headers={"Content-Type": "text/plain"},
            )
        ).status_code == 403


@pytest.mark.asyncio
async def test_key_rotation_accepts_previous_key() -> None:
    _, old_key = _make_encrypter()
    _, new_key = _make_encrypter()
    clock = FrozenClock(datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC))
    old_disk = MemoryDisk(encrypter=Encrypter(old_key), clock=clock)
    rotated_disk = MemoryDisk(encrypter=Encrypter(new_key, previous_keys=(old_key,)), clock=clock)
    signed = old_disk.temporary_url("a.txt", timedelta(minutes=5))
    query = urlsplit(signed.url).query
    verified = rotated_disk.verify_signed_request("GET", "a.txt", query)
    assert verified.path == "a.txt"


@pytest.mark.asyncio
async def test_storage_fake_and_manager() -> None:
    manager = StorageManager(default="local", disks={"local": MemoryDisk()})
    fake = manager.fake("local")
    assert isinstance(fake, StorageFake)
    await manager.disk().put("avatars/1.png", b"pngdata")
    fake.assert_exists("avatars/1.png")
    fake.assert_missing("avatars/2.png")
    fake.assert_content("avatars/1.png", b"pngdata")
    fake.assert_size("avatars/1.png", 7)
    fake.assert_count(1, "avatars/")
    with pytest.raises(StorageError):
        manager.disk("nonexistent")
    disp = safe_content_disposition("../dir/héllo\r\n.txt")
    assert "\r" not in disp and "\n" not in disp and "filename*=UTF-8''" in disp


@pytest.mark.integration
@pytest.mark.asyncio
async def test_s3_disk_live_rustfs_contract_and_presigned_urls() -> None:
    pair = _s3_disk_from_env()
    if pair is None:
        pytest.skip("KARU_TEST_S3_* env vars not set")
    disk, prefix = pair
    assert isinstance(disk, Disk)
    key = f"presign-{uuid.uuid4().hex[:8]}.txt"
    try:
        await contract_disk_operations(disk)

        # Real HTTP PUT + GET against obstore.sign() presigned URLs on live RustFS
        upload_req = disk.temporary_upload_url(
            key,
            timedelta(minutes=5),
            content_type="text/plain",
        )
        async with httpx2.AsyncClient(timeout=15.0) as http:
            put_res = await http.put(
                upload_req.url,
                content=b"presigned-rustfs-payload",
                headers=dict(upload_req.headers),
            )
            assert put_res.status_code in (200, 204), (
                f"PUT failed: {put_res.status_code} {put_res.text}"
            )

            get_req = disk.temporary_url(key, timedelta(minutes=5))
            get_res = await http.get(get_req.url)
            assert get_res.status_code == 200
            assert get_res.content == b"presigned-rustfs-payload"

        assert await disk.get(key) == b"presigned-rustfs-payload"
    finally:
        for obj_key in await disk.list():
            await disk.delete(obj_key)
        assert await disk.list() == [], f"Leftover objects under {prefix}"
