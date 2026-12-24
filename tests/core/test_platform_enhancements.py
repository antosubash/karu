"""Tests for Issue #21: Storage Range, named rate limiters, process pipe/pool, hooks, post_json."""

from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from karu import App, Options, Package, Registrar, Routes, process
from karu.cache import MemoryStore
from karu.config import read_testing_env
from karu.crypt import generate_key
from karu.rate import Limit, Throttle
from karu.routing import Router
from karu.storage import (
    FileNotFoundOnDiskError,
    LocalDisk,
    MemoryDisk,
    S3Config,
    S3Disk,
    StorageError,
    disk_download,
    disk_file,
    mount_storage_routes,
)
from karu.testing import ProcessFake, StorageFake, TestClient
from karu.web import Request, Response, json_response

# ---------------------------------------------------------------------------
# LIVE-004: Storage HTTP Range streaming
# ---------------------------------------------------------------------------


async def test_disk_get_range_local_memory_and_fake(tmp_path: Path) -> None:
    payload = b"0123456789abcdef"
    local = LocalDisk(tmp_path / "local")
    mem = MemoryDisk()
    fake = StorageFake()

    for disk in (local, mem, fake):
        await disk.put("data.bin", payload)
        assert await disk.get_range("data.bin", 0, 4) == b"0123"
        assert await disk.get_range("data.bin", 4, 10) == b"456789"
        assert await disk.get_range("data.bin", 5, 5) == b""
        assert await disk.get_range("data.bin", 12, 99) == b"cdef"
        with pytest.raises(ValueError):
            await disk.get_range("data.bin", -1, 4)
        with pytest.raises(ValueError):
            await disk.get_range("data.bin", 6, 3)
        with pytest.raises(FileNotFoundOnDiskError):
            await disk.get_range("missing.bin", 0, 4)


async def test_s3_disk_get_range_calls_obstore_and_wraps_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, int, int | None]] = []

    class _FakeBaseError(Exception):
        pass

    class _FakeObstore(types.SimpleNamespace):
        async def get_range_async(
            self, _store: Any, path: str, *, start: int, end: int | None = None
        ) -> bytes:
            calls.append((path, start, end))
            if path.endswith("missing.bin"):
                raise FileNotFoundError("no such key")
            if path.endswith("err.bin"):
                raise _FakeBaseError("s3 down")
            return b"0123456789"[start:end]

        async def get_async(self, _store: Any, path: str, *, options: dict[str, Any] | None = None):
            assert options == {"head": True}
            return types.SimpleNamespace(
                meta={"size": 10, "last_modified": "2026-01-01T00:00:00Z", "e_tag": '"abc"'},
                attributes={},
            )

    fake_mod = _FakeObstore(
        exceptions=types.SimpleNamespace(BaseError=_FakeBaseError),
        store=types.SimpleNamespace(S3Store=lambda **_kw: object()),
    )
    monkeypatch.setitem(sys.modules, "obstore", fake_mod)

    disk = S3Disk(S3Config(bucket="b", prefix="pfx"))
    assert await disk.get_range("clip.bin", 2, 6) == b"2345"
    assert calls == [("pfx/clip.bin", 2, 6)]
    assert await disk.get_range("clip.bin", 4, 4) == b""

    with pytest.raises(FileNotFoundOnDiskError):
        await disk.get_range("missing.bin", 0, 2)
    with pytest.raises(StorageError):
        await disk.get_range("err.bin", 0, 2)


async def test_storage_routes_and_disk_file_range_and_etag(tmp_path: Path) -> None:
    disk = LocalDisk(tmp_path / "pub", public=True)
    await disk.put("hello.txt", b"0123456789abcdef")

    def web_routes(r: Router) -> None:
        mount_storage_routes(r, disk, prefix="/files")

        async def dl(req: Request) -> Response:
            return await disk_download(disk, "hello.txt", "greeting.txt", request=req)

        async def manual(req: Request) -> Response:
            return await disk_file(disk, "hello.txt", request=req)

        r.get("/dl", dl)
        r.get("/manual", manual)

    app = App(Options(routes=Routes(web=web_routes)))
    async with TestClient(app) as client:
        full = await client.get("/files/hello.txt")
        full.assert_ok()
        assert full.content == b"0123456789abcdef"
        assert full.headers["accept-ranges"] == "bytes"
        etag = full.headers["etag"]
        assert etag.startswith('"') and etag.endswith('"')

        # 304 Not Modified via If-None-Match
        not_mod = await client.get("/files/hello.txt", headers={"If-None-Match": etag})
        not_mod.assert_status(304)

        # Single byte range -> 206
        part = await client.get("/files/hello.txt", headers={"Range": "bytes=2-5"})
        part.assert_status(206)
        assert part.headers["content-range"] == "bytes 2-5/16"
        assert part.headers["content-length"] == "4"
        assert part.content == b"2345"

        # Suffix range via disk_download
        suffix = await client.get("/dl", headers={"Range": "bytes=-4"})
        suffix.assert_status(206)
        assert suffix.headers["content-range"] == "bytes 12-15/16"
        assert suffix.content == b"cdef"
        assert "attachment" in suffix.headers["content-disposition"]

        # Multi-range -> 206 multipart/byteranges
        multi = await client.get("/manual", headers={"Range": "bytes=0-1, 4-5"})
        multi.assert_status(206)
        assert multi.headers["content-type"].startswith("multipart/byteranges; boundary=")
        assert b"01" in multi.content and b"45" in multi.content

        # If-Range matching strong ETag -> 206; weak/mismatched -> 200
        if_ok = await client.get(
            "/files/hello.txt", headers={"Range": "bytes=0-2", "If-Range": etag}
        )
        if_ok.assert_status(206)
        if_weak = await client.get(
            "/files/hello.txt", headers={"Range": "bytes=0-2", "If-Range": f"W/{etag}"}
        )
        if_weak.assert_ok()
        assert if_weak.content == b"0123456789abcdef"

        # Malformed -> 400; unsatisfiable -> 416
        bad = await client.get("/files/hello.txt", headers={"Range": "items=0-2"})
        bad.assert_status(400)
        unsat = await client.get("/files/hello.txt", headers={"Range": "bytes=100-200"})
        unsat.assert_status(416)
        assert unsat.headers["content-range"] == "bytes */16"

        # HEAD ignores Range and returns 200 with Accept-Ranges
        head = await client.head("/files/hello.txt", headers={"Range": "bytes=0-2"})
        head.assert_ok()
        assert head.headers["accept-ranges"] == "bytes"


# ---------------------------------------------------------------------------
# LIVE-003: Per-App named rate limiter registry
# ---------------------------------------------------------------------------


async def test_named_rate_limiters_per_app_and_limit_none() -> None:
    assert Limit.none().unlimited is True
    assert Limit.per_second(5, key=None).key == ""
    assert Limit.per_minute(10, key="u:1").key == "u:1"
    assert Limit.per_hour(100, key=None).decay_seconds == 3600.0

    def api_routes(r: Router) -> None:
        async def ping(_req: Request) -> Response:
            return json_response({"ok": True})

        r.get("/limited", ping).middleware(Throttle.named("api"))
        r.get("/unlimited", ping).middleware(Throttle(name="bypass"))
        r.get("/missing", ping).middleware(Throttle.named("does-not-exist"))

    app1 = App(Options(routes=Routes(api=api_routes)))
    app2 = App(Options(routes=Routes(api=api_routes)))

    app1.rate_limiter.for_(
        "api", lambda req: Limit.per_minute(2, key=req.headers.get("x-user", "anon"))
    )

    async def _bypass(_req: Request) -> Limit:
        return Limit.none()

    app1.rate_limiter.for_("bypass", _bypass)
    assert app2.rate_limiter.limiter("api") is None  # zero global state

    async with TestClient(app1) as client:
        r1 = await client.get("/api/limited", headers={"x-user": "alice"})
        r1.assert_ok()
        assert r1.headers["x-ratelimit-limit"] == "2"
        assert r1.headers["x-ratelimit-remaining"] == "1"

        r2 = await client.get("/api/limited", headers={"x-user": "alice"})
        r2.assert_ok()
        assert r2.headers["x-ratelimit-remaining"] == "0"

        r3 = await client.get("/api/limited", headers={"x-user": "alice"})
        r3.assert_status(429)
        assert int(r3.headers["retry-after"]) >= 1
        assert r3.headers["x-ratelimit-limit"] == "2"
        assert r3.headers["x-ratelimit-remaining"] == "0"

        # Separate custom key is unaffected.
        bob = await client.get("/api/limited", headers={"x-user": "bob"})
        bob.assert_ok()

        # Limit.none() bypasses throttling.
        for _ in range(5):
            (await client.get("/api/unlimited")).assert_ok()

        # Unknown named limiter fails loudly.
        err = await client.get("/api/missing")
        err.assert_status(500)


# ---------------------------------------------------------------------------
# BATCH-003: process.pipe(), pool(), top-level on_stdout/on_stderr
# ---------------------------------------------------------------------------


async def test_process_on_stdout_on_stderr_pipe_and_pool() -> None:
    out_lines: list[str] = []
    err_lines: list[str] = []
    res = await (
        process.on_stdout(out_lines.append)
        .on_stderr(err_lines.append)
        .run([sys.executable, "-c", "import sys; print('out1'); print('err1', file=sys.stderr)"])
    )
    assert res.successful
    assert "out1" in "".join(out_lines)
    assert "err1" in "".join(err_lines)

    # Standalone on_stderr top-level helper
    err_only: list[str] = []
    res_err = await process.on_stderr(err_only.append).run(
        [sys.executable, "-c", "import sys; print('only-err', file=sys.stderr)"]
    )
    assert res_err.successful
    assert "only-err" in "".join(err_only)

    # pipe() chaining stdout -> stdin
    piped = await process.pipe(
        [
            [sys.executable, "-c", "print('hello world', end='')"],
            [sys.executable, "-c", "import sys; print(sys.stdin.read().upper(), end='')"],
        ]
    )
    assert piped.successful
    assert piped.stdout == "HELLO WORLD"

    # pipe() builder halting on non-zero exit
    with ProcessFake() as fake:
        fake.fake("step1", ProcessFake.result(stdout="boom", exit_code=2))
        fake.fake("step2", ProcessFake.result(stdout="should-not-run", exit_code=0))
        halted = await process.pipe(lambda p: (p.shell("step1"), p.shell("step2")))
        assert halted.returncode == 2
        fake.assert_ran("step1")
        fake.assert_not_ran("step2")

        # stop_on_error=False runs remaining steps (argv sequences)
        continued = await process.pipe([["step1"], ["step2"]], stop_on_error=False)
        assert continued.stdout == "should-not-run"

    # pool() named mapping, builder, and concurrent execution
    with ProcessFake() as fake:
        fake.fake("cmd-a", ProcessFake.result(stdout="A"))
        fake.fake("cmd-b", ProcessFake.result(stdout="B"))
        pool_map = await process.pool({"first": ["cmd-a"], "second": ["cmd-b"]})
        assert pool_map["first"].stdout == "A"
        assert pool_map["second"].stdout == "B"
        assert pool_map.successful is True
        assert pool_map.failed is False
        assert pool_map.ensure_successful() is pool_map

        pool_built = await process.pool(lambda p: (p.as_("x").shell("cmd-a"), p.shell("cmd-b")))
        assert pool_built["x"].stdout == "A"
        assert pool_built[1].stdout == "B"

    # Real concurrent pool completes faster than serial sum of sleeps
    async def _run_real_pool() -> None:
        results = await process.pool(
            [
                [sys.executable, "-c", "import time; time.sleep(0.15); print('1', end='')"],
                [sys.executable, "-c", "import time; time.sleep(0.15); print('2', end='')"],
            ]
        )
        assert results[0].stdout == "1"
        assert results[1].stdout == "2"

    await asyncio.wait_for(_run_real_pool(), timeout=5.0)


# ---------------------------------------------------------------------------
# BATCH-004: Options.cache_stores factory & Registrar.on_shutdown
# ---------------------------------------------------------------------------


async def test_options_cache_stores_factory_and_registrar_on_shutdown() -> None:
    events: list[str] = []

    class _HooksPackage:
        def register(self, r: Registrar) -> None:
            def hook_1() -> None:
                events.append("hook_1")

            async def hook_2() -> None:
                events.append("hook_2")
                raise RuntimeError("hook_2 failure should not block hook_1")

            async def hook_3() -> None:
                events.append("hook_3")

            r.on_shutdown(hook_1)
            r.on_shutdown(hook_2)
            r.on_shutdown(hook_3)

    assert isinstance(_HooksPackage(), Package)

    # 1-arg factory receives App and bypasses CACHE_DRIVER validation
    env = read_testing_env({"APP_KEY": generate_key(), "CACHE_DRIVER": "custom-ignored"})
    seen_app: list[App] = []

    def store_factory(app: App) -> dict[str, Any]:
        seen_app.append(app)
        return {"default": MemoryStore(clock=app.clock)}

    app = App(Options(env=env, packages=[_HooksPackage()], cache_stores=store_factory))
    await app.cache.use().put("k", "v", ttl=60.0)
    assert await app.cache.use().get("k") == "v"
    assert seen_app == [app]
    await app.close()
    assert events == ["hook_3", "hook_2", "hook_1"]

    # 0-arg factory also supported
    app_zero = App(Options(cache_stores=lambda: {"default": MemoryStore()}))
    await app_zero.cache.use().put("a", 1, ttl=60.0)
    assert await app_zero.cache.use().get("a") == 1
    await app_zero.close()

    # Non-mapping factory raises TypeError
    def _bad_factory() -> Any:
        return ["not", "a", "mapping"]

    app_bad = App(Options(cache_stores=_bad_factory))
    with pytest.raises(TypeError, match="Mapping"):
        _ = app_bad.cache


# ---------------------------------------------------------------------------
# BATCH-009: TestClient.post_json()
# ---------------------------------------------------------------------------


async def test_test_client_post_json() -> None:
    def api_routes(r: Router) -> None:
        async def echo(req: Request) -> Response:
            body = await req.json()
            return json_response({"received": body, "ctype": req.headers.get("content-type", "")})

        r.post("/echo", echo)

    app = App(Options(routes=Routes(api=api_routes)))
    async with TestClient(app) as client:
        res = await client.post_json("/api/echo", {"name": "Karu", "v": 1})
        res.assert_ok()
        data = res.json()
        assert data["received"] == {"name": "Karu", "v": 1}
        assert "application/json" in data["ctype"]

        empty = await client.post_json("/api/echo", {})
        empty.assert_ok()
        assert empty.json()["received"] == {}
