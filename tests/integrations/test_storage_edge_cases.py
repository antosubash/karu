"""Storage regressions: isolation between disks, ranges, odd keys, S3 settings and fakes."""

from __future__ import annotations

import dataclasses
import io
from collections.abc import AsyncIterator, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from pydantic import BaseModel

from karu import App, Options, Routes, StartupError
from karu._internal.json import SecretStr
from karu.config.env import read_testing_env
from karu.crypt import Encrypter, generate_key
from karu.crypt.types import MissingKeyError
from karu.routing import Router
from karu.storage import (
    Disk,
    InvalidSignatureError,
    LocalDisk,
    MemoryDisk,
    PathConflictError,
    PathTraversalError,
    S3Config,
    S3Disk,
    StorageError,
    StorageManager,
    disk_file,
    guess_content_type,
    mount_storage_routes,
)
from karu.testing import StorageFake, TestClient
from karu.validation import FileRule, UploadedFile, UploadFile, ValidationError, field, validate
from karu.web import Request, Response, json_response

_MINUTE = timedelta(minutes=1)
_HUGE_NUMBER = "9" * 5000


def _app(
    routes: Callable[[Router], object],
    tmp_path: Path,
    filesystems: dict[str, Any] | None = None,
    /,
    **env: str,
) -> App:
    values = {"APP_KEY": generate_key(), **env}
    fs_overrides: dict[str, Any] = {
        "local_root": str(tmp_path / "private"),
        "public_root": str(tmp_path / "public"),
        **(filesystems or {}),
    }
    return App(
        Options(
            env=read_testing_env(values),
            configure=lambda cfg, _: dataclasses.replace(
                cfg, filesystems=dataclasses.replace(cfg.filesystems, **fs_overrides)
            ),
            routes=Routes(api=routes, api_prefix=""),
        )
    )


class Wrapper:
    """A disk around another one, as an app would write for logging or metrics."""

    def __init__(self, disk: Disk) -> None:
        self._disk = disk

    def __getattr__(self, name: str) -> Any:
        return getattr(self._disk, name)


def _public_routes(router: Router) -> None:
    mount_storage_routes(router, "public")


# --- Signed URLs -----------------------------------------------------------------------------


async def test_url_signed_for_the_private_disk_is_refused_by_the_public_one(tmp_path: Path) -> None:
    app = _app(_public_routes, tmp_path)
    async with TestClient(app) as client:
        upload = app.storage.disk("local").temporary_upload_url("contracts/a.txt", _MINUTE)
        assert (await client.put(upload.url, content=b"secret")).status_code == 403
        assert not await app.storage.disk("public").exists("contracts/a.txt")

        own = app.storage.disk("public").temporary_upload_url("a.txt", _MINUTE)
        assert (await client.put(own.url, content=b"ok")).status_code == 204


async def test_disks_without_a_name_use_the_one_they_are_registered_under(tmp_path: Path) -> None:
    encrypter = Encrypter(generate_key())
    disks = {name: LocalDisk(tmp_path / name, encrypter=encrypter) for name in ("one", "two")}
    app = App(
        Options(
            env=read_testing_env({}),
            disks=dict(disks),
            routes=Routes(api=lambda r: mount_storage_routes(r, "two"), api_prefix=""),
        )
    )
    async with TestClient(app) as client:
        for name, status in (("one", 403), ("two", 204)):
            signed = disks[name].temporary_upload_url("a.txt", _MINUTE)
            assert (await client.put(signed.url, content=b"x")).status_code == status


def test_disks_of_a_manager_refuse_each_others_urls() -> None:
    encrypter = Encrypter(generate_key())
    wrapped: Any = Wrapper(MemoryDisk(encrypter=encrypter))
    manager = StorageManager(disks={"a": MemoryDisk(encrypter=encrypter), "b": wrapped})
    query = urlsplit(manager.disk("a").temporary_upload_url("x", _MINUTE).url).query
    with pytest.raises(InvalidSignatureError):
        wrapped.verify_signed_request("PUT", "x", query)
    own = urlsplit(wrapped.temporary_upload_url("x", _MINUTE).url).query
    assert wrapped.verify_signed_request("PUT", "x", own).path == "x"


async def test_storage_url_settings_set_the_prefix_and_the_host(tmp_path: Path) -> None:
    def routes(router: Router) -> None:
        mount_storage_routes(router, "local", prefix="/private")
        mount_storage_routes(router, "public")

    app = _app(
        routes,
        tmp_path,
        {"local_url": "/private"},
        STORAGE_PUBLIC_URL="https://files.example.com/storage/",
    )
    async with TestClient(app) as client:
        local, public = app.storage.disk("local"), app.storage.disk("public")
        assert public.url("a b.txt") == "https://files.example.com/storage/a%20b.txt"
        await local.put("a.txt", b"private")
        signed = local.temporary_url("a.txt", _MINUTE)
        assert signed.url.startswith("/private/a.txt?")
        assert (await client.get(signed.url)).content == b"private"


@pytest.mark.parametrize(
    "url", ["files.example.com/storage", "//cdn.example.com/x", "localhost:8000/x", "/x?a=1"]
)
def test_an_unclear_storage_url_stops_startup(tmp_path: Path, url: str) -> None:
    with pytest.raises(StartupError, match="STORAGE_PUBLIC_URL"):
        _app(_public_routes, tmp_path, STORAGE_PUBLIC_URL=url)


async def test_a_wrapper_around_a_disk_can_be_mounted(tmp_path: Path) -> None:
    disk = LocalDisk(tmp_path, encrypter=Encrypter(generate_key()))
    await disk.put("a.txt", b"x")
    wrapper: Any = Wrapper(disk)
    async with TestClient(_app(lambda r: mount_storage_routes(r, wrapper), tmp_path)) as client:
        assert (await client.get(disk.temporary_url("a.txt", _MINUTE).url)).content == b"x"


async def test_a_disk_without_a_key_refuses_signed_requests(tmp_path: Path) -> None:
    disk = LocalDisk(tmp_path / "plain", public=True)
    await disk.put("a.txt", b"x")
    async with TestClient(_app(lambda r: mount_storage_routes(r, disk), tmp_path)) as client:
        assert (await client.put("/storage/a.txt", content=b"y")).status_code == 403
        assert (await client.get("/storage/a.txt?signature=1&expires=1")).status_code == 403
        assert (await client.get("/storage/a.txt")).content == b"x"


async def test_a_filename_can_not_be_added_to_a_signed_url() -> None:
    disk = MemoryDisk(encrypter=Encrypter(generate_key()))
    query = urlsplit(disk.temporary_url("a.txt", _MINUTE).url).query
    assert disk.verify_signed_request("GET", "a.txt", query).filename is None
    for extra in ("&filename=", "&content_type="):
        with pytest.raises(InvalidSignatureError):
            disk.verify_signed_request("GET", "a.txt", query + extra)


async def test_only_a_signature_parameter_asks_for_a_signed_url(tmp_path: Path) -> None:
    app = _app(_public_routes, tmp_path)
    async with TestClient(app) as client:
        await app.storage.disk("public").put("a.txt", b"x")
        assert (await client.get("/storage/a.txt?utm=signature-launch")).status_code == 200
        assert (await client.get("/storage/a.txt?signature=bad")).status_code == 403
        assert (await client.get("/storage/a.txt?Signature=bad")).status_code == 403
        assert (await client.get("/storage/a.txt?%73ignature=bad")).status_code == 403


async def test_very_long_numbers_are_client_errors(tmp_path: Path) -> None:
    app = _app(_public_routes, tmp_path)
    async with TestClient(app) as client:
        await app.storage.disk("public").put("a.txt", b"x")
        url = f"/storage/a.txt?signature=a&expires={_HUGE_NUMBER}"
        assert (await client.get(url)).status_code == 403
        ranged = await client.get("/storage/a.txt", headers={"Range": f"bytes=0-{_HUGE_NUMBER}"})
        assert ranged.status_code == 400


# --- Responses -------------------------------------------------------------------------------


async def test_private_files_stay_out_of_shared_caches(tmp_path: Path) -> None:
    disks = {
        public: MemoryDisk(public=public, encrypter=Encrypter(generate_key()))
        for public in (True, False)
    }
    for disk in disks.values():
        await disk.put("a.txt", b"0123456789")

    def routes(router: Router) -> None:
        async def private(request: Request) -> Response:
            return await disk_file(disks[False], "a.txt", request=request)

        async def public(request: Request) -> Response:
            return await disk_file(disks[True], "a.txt", request=request)

        router.get("/private", private)
        router.get("/public", public)

    async with TestClient(_app(routes, tmp_path)) as client:
        full = await client.get("/private")
        assert full.headers["cache-control"] == "private, no-cache"
        for headers, status in (
            ({"Range": "bytes=0-1"}, 206),
            ({"If-None-Match": full.headers["etag"]}, 304),
        ):
            response = await client.get("/private", headers=headers)
            assert response.status_code == status
            assert response.headers["cache-control"] == "private, no-cache"
        assert (await client.get("/public")).headers["cache-control"] == "public, max-age=3600"


async def test_text_files_are_served_as_utf8(tmp_path: Path) -> None:
    app = _app(_public_routes, tmp_path)
    async with TestClient(app) as client:
        disk = app.storage.disk("public")
        await disk.put("n.txt", "é")
        await disk.put("n.png", b"x")
        plain = await client.get("/storage/n.txt")
        assert plain.headers["content-type"] == "text/plain; charset=utf-8"
        part = await client.get("/storage/n.txt", headers={"Range": "bytes=0-0"})
        assert part.headers["content-type"] == "text/plain; charset=utf-8"
        assert (await client.get("/storage/n.png")).headers["content-type"] == "image/png"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("export.csv.gz", "application/gzip"),
        ("backup.tar.bz2", "application/x-bzip2"),
        ("logs.txt.xz", "application/x-xz"),
        ("page.html.br", "application/octet-stream"),
        ("export.csv", "text/csv"),
        ("unknown", "application/octet-stream"),
    ],
)
def test_guess_content_type_describes_the_stored_bytes(name: str, expected: str) -> None:
    assert guess_content_type(name) == expected


async def test_a_range_comes_from_one_version_of_the_file(tmp_path: Path) -> None:
    disk = LocalDisk(tmp_path)
    await disk.put("a.bin", b"a" * 200_000)
    received = bytearray()
    async for chunk in disk.get_stream("a.bin", start=10, end=190_000):
        if not received:
            await disk.put("a.bin", b"b" * 200_000)
        received += chunk
    assert bytes(received) == b"a" * 189_990


async def test_a_range_response_opens_the_file_once(tmp_path: Path) -> None:
    opened: list[tuple[int, int | None]] = []

    class CountingDisk(MemoryDisk):
        def get_stream(
            self, path: str, *, start: int = 0, end: int | None = None, chunk_size: int = 65536
        ) -> AsyncIterator[bytes]:
            opened.append((start, end))
            return super().get_stream(path, start=start, end=end, chunk_size=chunk_size)

    disk = CountingDisk(public=True)
    await disk.put("a.bin", b"x" * 300_000)
    async with TestClient(_app(lambda r: mount_storage_routes(r, disk), tmp_path)) as client:
        response = await client.get("/storage/a.bin", headers={"Range": "bytes=5-"})
        assert response.status_code == 206
        assert len(response.content) == 299_995
    assert opened == [(5, 300_000)]


async def test_several_ranges_never_mix_two_versions(tmp_path: Path) -> None:
    class ReplacedDisk(MemoryDisk):
        async def get_stream(
            self, path: str, *, start: int = 0, end: int | None = None, chunk_size: int = 65536
        ) -> AsyncIterator[bytes]:
            async for chunk in super().get_stream(path, start=start, end=end):
                yield chunk
            await self.put(path, b"b" * 100)

    disk = ReplacedDisk(public=True)
    await disk.put("a.bin", b"a" * 100)
    async with TestClient(_app(lambda r: mount_storage_routes(r, disk), tmp_path)) as client:
        with pytest.raises(RuntimeError, match="File changed"):
            await client.get("/storage/a.bin", headers={"Range": "bytes=0-1, 50-51"})


# --- Keys on the local disk --------------------------------------------------------------------


async def test_emptied_folders_do_not_hide_keys(tmp_path: Path) -> None:
    disks: tuple[Disk, ...] = (LocalDisk(tmp_path), MemoryDisk())
    for disk in disks:
        await disk.put("docs/deep/a.txt", b"a")
        await disk.put("docs.txt", b"b")
        await disk.delete("docs/deep/a.txt")
        assert await disk.list("docs") == ["docs.txt"]
        await disk.delete("docs/deep")
        assert not await disk.exists("docs/deep")


async def test_writes_that_collide_with_a_file_or_folder(tmp_path: Path) -> None:
    disk = LocalDisk(tmp_path)
    await disk.put("docs/a.txt", b"a")
    for write in (
        disk.put("docs", b"x"),
        disk.put("docs/a.txt/b.txt", b"x"),
        disk.copy("docs/a.txt", "docs"),
        disk.move("docs/a.txt", "docs"),
    ):
        with pytest.raises(PathConflictError):
            await write
    assert await disk.list() == ["docs/a.txt"]


async def test_a_folder_removed_during_a_write_is_a_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from karu.storage import _fs_ops, path_safety

    real_check = path_safety.check_target

    def remove_folder_first(parent_fd: int, leaf: str, rel_path: str) -> None:
        real_check(parent_fd, leaf, rel_path)
        (tmp_path / "docs").rmdir()

    monkeypatch.setattr(path_safety, "check_target", remove_folder_first)
    with pytest.raises(PathConflictError):
        await LocalDisk(tmp_path).put("docs/a.txt", b"x")

    (tmp_path / "a.txt").write_bytes(b"a")
    monkeypatch.setattr(_fs_ops, "check_target", remove_folder_first)
    with pytest.raises(PathConflictError, match=r"docs/a\.txt"):
        await LocalDisk(tmp_path).move("a.txt", "docs/a.txt")
    assert (tmp_path / "a.txt").exists()


async def test_a_symlink_is_still_refused_as_a_folder(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    disk = LocalDisk(tmp_path / "disk")
    await disk.put("a.txt", b"a")
    (tmp_path / "disk" / "link").symlink_to(outside)
    for call in (
        disk.exists("link/a.txt"),
        disk.put("link/a.txt", b"x"),
        disk.put("link", b"x"),
        disk.list("link/"),
        disk.delete("link"),
    ):
        with pytest.raises(PathTraversalError):
            await call


async def test_odd_keys_are_client_errors_over_http(tmp_path: Path) -> None:
    app = _app(_public_routes, tmp_path)
    async with TestClient(app) as client:
        disk = app.storage.disk("public")
        await disk.put("docs/a.txt", b"a")
        too_long = "a" * 300
        assert not await disk.exists(too_long)
        await disk.delete(too_long)
        assert await disk.list(too_long) == []
        assert (await client.get(f"/storage/{too_long}")).status_code == 404
        assert (await client.get("/storage/docs/a.txt/x")).status_code == 404
        for key, status in ((too_long, 400), (f"{too_long}/x", 400), ("docs", 409)):
            signed = disk.temporary_upload_url(key, _MINUTE)
            assert (await client.put(signed.url, content=b"x")).status_code == status


# --- S3 ----------------------------------------------------------------------------------------


def _s3(**config: Any) -> S3Disk:
    return S3Disk(
        S3Config(
            bucket="b",
            access_key_id="AK",
            secret_access_key=SecretStr("SK"),
            endpoint="http://127.0.0.1:9",
            allow_http=True,
            **config,
        )
    )


def test_s3_keys_are_not_mixed_with_a_session_token_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("obstore")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "ENVTOKEN")

    def token(disk: S3Disk) -> list[str] | None:
        query = parse_qs(urlsplit(disk.temporary_url("a.txt", _MINUTE).url).query)
        assert query["X-Amz-Credential"][0].startswith("AK/")
        return query.get("X-Amz-Security-Token")

    assert token(_s3()) is None
    assert token(_s3(session_token=SecretStr("OWN"))) == ["OWN"]


@pytest.mark.parametrize("path_style", [None, True, False])
def test_s3_public_and_signed_urls_agree(path_style: bool | None) -> None:
    pytest.importorskip("obstore")
    disk = _s3(force_path_style=path_style)
    assert disk.temporary_url("d/k.txt", _MINUTE).url.split("?")[0] == disk.url("d/k.txt")


async def test_s3_list_does_not_read_unrelated_folders(monkeypatch: pytest.MonkeyPatch) -> None:
    obstore = pytest.importorskip("obstore")
    from obstore.store import MemoryStore

    listed: list[str | None] = []
    real_list = obstore.list

    def spy(store: Any, prefix: str | None = None, **kwargs: Any) -> Any:
        listed.append(prefix)
        return real_list(store, prefix=prefix, **kwargs)

    monkeypatch.setattr(obstore, "list", spy)
    for prefix in ("", "pfx"):
        listed.clear()
        disk = S3Disk(S3Config(bucket="b", prefix=prefix))
        disk._store = MemoryStore()
        for key in ("doc.txt", "other/doc.txt", "sub/doc.txt"):
            await disk.put(key, b"x")
        assert await disk.list("doc") == ["doc.txt"]
        assert await disk.list("sub/d") == ["sub/doc.txt"]
        assert listed == [f"{prefix}/doc/".lstrip("/"), f"{prefix}/sub/d/".lstrip("/")]


async def test_s3_stream_stays_on_one_version(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("obstore")
    from obstore.store import MemoryStore

    monkeypatch.setattr("karu.storage.s3._STREAM_PART_BYTES", 10)
    disk = S3Disk(S3Config(bucket="b"))
    disk._store = MemoryStore()
    await disk.put("a.bin", bytes(range(35)))

    async def read(start: int, end: int | None) -> bytes:
        return b"".join([c async for c in disk.get_stream("a.bin", start=start, end=end)])

    assert await read(0, None) == bytes(range(35))
    assert await read(3, 27) == bytes(range(3, 27))
    assert await read(25, 99) == bytes(range(25, 35))
    await disk.put("empty.bin", b"")
    assert [c async for c in disk.get_stream("empty.bin")] == []

    with pytest.raises(StorageError):
        async for _ in disk.get_stream("a.bin", start=1):
            await disk.put("a.bin", b"new content, long enough for another part")


@pytest.mark.parametrize("name", ["S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY", "S3_SESSION_TOKEN"])
def test_incomplete_s3_keys_stop_startup(tmp_path: Path, name: str) -> None:
    with pytest.raises(StartupError, match="S3 keys are incomplete"):
        _app(_public_routes, tmp_path, S3_BUCKET="b", **{name: "x"})


# --- Fakes -------------------------------------------------------------------------------------


def test_a_faked_s3_disk_can_sign_urls() -> None:
    manager = StorageManager(
        default="s3",
        disks={"s3": _s3(), "local": MemoryDisk(encrypter=Encrypter(generate_key()))},
    )
    assert "signature=" in manager.fake().temporary_url("a.txt", _MINUTE).url


def test_a_fake_does_not_hide_that_a_disk_has_no_key(tmp_path: Path) -> None:
    manager = StorageManager(
        disks={
            "local": MemoryDisk(encrypter=Encrypter(generate_key())),
            "docs": LocalDisk(tmp_path),
        }
    )
    with pytest.raises(MissingKeyError):
        manager.fake("docs").temporary_url("a.txt", _MINUTE)


async def test_fake_disk_replaces_the_default_disk(tmp_path: Path) -> None:
    app = _app(_public_routes, tmp_path, FILESYSTEM_DISK="public")
    async with TestClient(app) as client:
        real = app.storage.disk()
        with client.fake_disk() as fake:
            assert isinstance(fake, StorageFake)
            await app.storage.disk().put("a.txt", b"x")
        fake.assert_exists("a.txt")
        assert app.storage.disk() is real
        assert not (tmp_path / "public").exists()


# --- Uploads -----------------------------------------------------------------------------------


class _UploadForm(BaseModel):
    attachment: UploadedFile
    cover: UploadedFile | None = None


async def test_file_inputs_left_empty_count_as_missing(tmp_path: Path) -> None:
    async def store(request: Request) -> Response:
        data = await request.validate(_UploadForm)
        assert await request.file("cover") is None
        assert len(await request.files("cover")) == 1  # keeps its position among repeated rows
        return json_response({"name": data.attachment.filename, "cover": data.cover is not None})

    blank = b'--B\r\nContent-Disposition: form-data; name="%s"; filename=""\r\n\r\n\r\n'
    named = b'--B\r\nContent-Disposition: form-data; name="%s"; filename="a.txt"\r\n\r\n\r\n'
    headers = {"Content-Type": "multipart/form-data; boundary=B", "Accept": "application/json"}
    async with TestClient(_app(lambda r: r.post("/up", store), tmp_path)) as client:
        both_blank = blank % b"attachment" + blank % b"cover" + b"--B--\r\n"
        refused = await client.post("/up", content=both_blank, headers=headers)
        assert refused.status_code == 422
        assert list(refused.json()["errors"]) == ["attachment"]

        empty_file = named % b"attachment" + blank % b"cover" + b"--B--\r\n"
        for url in ("/up", "/up?cover=1"):
            accepted = await client.post(url, content=empty_file, headers=headers)
            assert accepted.json() == {"name": "a.txt", "cover": False}


async def test_file_rule_reads_only_what_it_needs() -> None:
    class CountingFile(io.BytesIO):
        largest = 0

        def read(self, size: int | None = -1, /) -> bytes:
            data = super().read(size)
            self.largest = max(self.largest, len(data))
            return data

    content = b"%PDF-1.7\n" + b"x" * 1_000_000
    raw = CountingFile(content)
    upload = UploadFile(file=raw, filename="a.pdf", size=len(content))
    form = {"attachment": upload}
    await validate(_UploadForm, form, field("attachment", FileRule(mimes=("application/pdf",))))
    with pytest.raises(ValidationError):
        await validate(_UploadForm, form, field("attachment", FileRule(max_bytes=1_000_000)))
    assert raw.largest <= 64 * 1024
    assert await upload.read() == content
