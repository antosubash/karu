"""Stored uploads, mounted disk URLs, the public disk on S3 and what public files send."""

from __future__ import annotations

import dataclasses
import io
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.datastructures import Headers, UploadFile

from karu import App, Options, Routes, StartupError
from karu._internal.errors import ScopeError
from karu.config import Config
from karu.config.env import read_testing_env
from karu.storage import (
    MemoryDisk,
    S3Config,
    S3Disk,
    disk_download,
    disk_file,
    mount_storage_routes,
    store_upload,
)
from karu.storage._s3_helpers import s3_errors, s3_not_found
from karu.storage.contracts import StorageError
from karu.testing import TestClient

_PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 100


def _upload(name: str, data: bytes) -> UploadFile:
    return UploadFile(io.BytesIO(data), filename=name, size=len(data), headers=Headers({}))


@pytest.mark.parametrize(
    ("name", "data", "extension"),
    [
        ("my photo <1>.PNG", _PNG, ".png"),
        ("really.jpg", _PNG, ".png"),
        ("noext", _PNG, ".png"),
        ("notes.txt", b"hello", ".txt"),
        ("data.csv", b"a,b\n1,2", ".csv"),
        ("page.html", b"<html></html>", ""),
        ("logo.svg", b"<svg></svg>", ""),
        ("run.js", b"alert(1)", ""),
        ("../../etc/passwd", b"x", ""),
        ("book.epub", b"PK\x03\x04" + b"0" * 40, ".epub"),
        ("x.we!rd", b"x", ""),
        ("evil.xslt", b"<a/>", ""),
        ("feed.rdf", b"x", ""),
        ("sound.wav", b"RIFF0000WAVE", ".wav"),
        ("film.ogv", b"OggS0000", ".ogv"),
    ],
)
async def test_a_stored_upload_gets_a_new_safe_name(name: str, data: bytes, extension: str) -> None:
    disk = MemoryDisk()
    upload = _upload(name, data)
    first = await store_upload(upload, "avatars", disk=disk)
    second = await store_upload(upload, "/avatars/", disk=disk)
    assert first != second
    directory, _, stored = first.partition("/")
    assert directory == "avatars"
    assert stored[32:] == extension
    assert await disk.get(first) == await disk.get(second) == data
    assert await upload.read() == data


async def test_a_large_upload_is_stored_whole_and_a_blank_one_refused() -> None:
    disk = MemoryDisk()
    data = bytes(range(256)) * 20_000  # more than one chunk
    assert await disk.get(await store_upload(_upload("big.bin", data), disk=disk)) == data
    with pytest.raises(ValueError, match="No file"):
        await store_upload(_upload("", b""), disk=disk)


async def test_store_upload_finds_a_disk_of_the_app() -> None:
    app = App(Options(env=read_testing_env({})))
    async with app.scope():
        app.storage.fake("public")
        path = await store_upload(_upload("a.png", _PNG), disk="public")
        assert await app.storage.disk("public").exists(path)


def _app(mounts: Any, *, filesystems: dict[str, Any] | None = None, **env: str) -> App:
    def _configure(cfg: Config, _: Any) -> Config:
        return dataclasses.replace(
            cfg, filesystems=dataclasses.replace(cfg.filesystems, **(filesystems or {}))
        )

    return App(
        Options(
            env=read_testing_env(env),
            configure=_configure if filesystems else None,
            routes=Routes(bare=mounts),
        )
    )


def test_a_private_disk_mounted_elsewhere_than_its_urls_stops_startup() -> None:
    with pytest.raises(StartupError, match="mounted at '/files'"):
        _app(lambda r: mount_storage_routes(r, "local", prefix="/files"))
    with pytest.raises(StartupError, match="mounted at '/storage'"):
        _app(lambda r: mount_storage_routes(r, "local"), filesystems={"local_url": "/files"})


def test_a_private_disk_without_signed_routes_stops_startup() -> None:
    with pytest.raises(StartupError, match="signed route verification"):
        _app(lambda r: mount_storage_routes(r, "s3"), S3_BUCKET="b")


@pytest.mark.parametrize("group", ["", "/app"])
async def test_a_signed_link_works_on_a_matching_mount(group: str, tmp_path: Path) -> None:
    def mounts(router: Any) -> None:
        if group:
            router.prefix(group).group(lambda r: mount_storage_routes(r, "local", prefix="/f"))
        else:
            mount_storage_routes(router, "local", prefix="/f")

    app = _app(mounts, filesystems={"local_url": f"{group}/f", "local_root": str(tmp_path)})
    async with TestClient(app) as client:
        async with app.scope():
            disk = app.storage.disk("local")
            await disk.put("a.txt", b"hi")
            url = disk.temporary_url("a.txt", timedelta(minutes=5)).url
        response = await client.get(url)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "private, no-cache"


@pytest.mark.parametrize(
    ("fs", "expected"),
    [
        ({}, "public, max-age=3600"),
        ({"public_cache_control": "public, max-age=60"}, "public, max-age=60"),
    ],
)
async def test_public_files_say_how_long_to_keep_them(
    fs: dict[str, str], expected: str, tmp_path: Path
) -> None:
    app = _app(
        lambda r: mount_storage_routes(r, "public"),
        filesystems={"public_root": str(tmp_path), **fs},
    )
    async with TestClient(app) as client:
        async with app.scope():
            await app.storage.disk("public").put("a.txt", b"hi")
        response = await client.get("/storage/a.txt")
        assert response.headers["cache-control"] == expected


async def test_the_public_disk_can_live_in_the_bucket() -> None:
    env = {
        "STORAGE_PUBLIC_DRIVER": "s3",
        "S3_BUCKET": "assets",
        "STORAGE_PUBLIC_URL": "https://cdn.example.com",
    }
    app = App(Options(env=read_testing_env(env)))
    async with app.scope():
        public = app.storage.disk("public")
        assert isinstance(public, S3Disk)
        assert public.public
        assert public.url("a b.png") == "https://cdn.example.com/public/a%20b.png"
        assert public.cache_control == "public, max-age=3600"
        assert app.storage.disk("s3") is not public


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"STORAGE_PUBLIC_DRIVER": "s3"}, "S3_BUCKET is not set"),
        ({"STORAGE_PUBLIC_DRIVER": "gcs"}, "must be 'local' or 's3'"),
        (
            {"STORAGE_PUBLIC_DRIVER": "s3", "S3_BUCKET": "b", "STORAGE_PUBLIC_URL": "/files"},
            "must be a full",
        ),
        ({"S3_BUCKET": "b", "S3_ENDPOINT": "http://localhost:9000"}, "S3_ALLOW_HTTP=true"),
    ],
)
def test_wrong_storage_settings_stop_startup(env: dict[str, str], message: str) -> None:
    with pytest.raises(StartupError, match=message):
        App(Options(env=read_testing_env(env)))


def test_an_http_endpoint_needs_to_be_allowed() -> None:
    with pytest.raises(ValueError, match="S3_ALLOW_HTTP"):
        S3Config(bucket="b", endpoint="http://localhost:9000")


@pytest.mark.parametrize("wrapper", [s3_errors, s3_not_found])
def test_a_missing_bucket_says_so(wrapper: Any) -> None:
    obstore = SimpleNamespace(exceptions=SimpleNamespace(BaseError=RuntimeError))
    with (
        pytest.raises(StorageError, match="Check S3_BUCKET") as failed,
        wrapper(obstore, "put", "a.txt"),
    ):
        raise FileNotFoundError("<Error><Code>NoSuchBucket</Code></Error>")
    assert failed.value.status_code == 500


async def test_disk_file_and_disk_download_accept_disk_name_strings() -> None:
    def routes(r: Any) -> None:
        async def show(req: Any) -> Any:
            return await disk_file("public", "docs/hello.txt", request=req)

        async def dl(req: Any) -> Any:
            return await disk_download("public", "docs/hello.txt", "greeting.txt", request=req)

        r.get("/inline", show)
        r.get("/download", dl)

    app = _app(routes)
    async with TestClient(app) as client:
        async with app.scope():
            app.storage.fake("public")
            await app.storage.disk("public").put("docs/hello.txt", b"hello world")

            inline_resp = await disk_file("public", "docs/hello.txt")
            assert inline_resp.headers["x-content-type-options"] == "nosniff"
            dl_resp = await disk_download("public", "docs/hello.txt", "greeting.txt")
            assert "attachment" in dl_resp.headers["content-disposition"]
            assert "greeting.txt" in dl_resp.headers["content-disposition"]

            with pytest.raises(StorageError, match="not configured"):
                await disk_file("missing", "docs/hello.txt")

        r_inline = await client.get("/inline")
        assert r_inline.status_code == 200
        assert r_inline.text == "hello world"
        assert r_inline.headers["x-content-type-options"] == "nosniff"

        r_dl = await client.get("/download")
        assert r_dl.status_code == 200
        assert r_dl.text == "hello world"
        assert "attachment" in r_dl.headers["content-disposition"]
        assert "greeting.txt" in r_dl.headers["content-disposition"]

    with pytest.raises(ScopeError, match=r"karu\.storage\.disk_download"):
        await disk_download("public", "docs/hello.txt")
