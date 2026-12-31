"""Tests for custom storage drivers and QUEUE_CACHE_STORE named queue cache store."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import pytest

from karu import App, Options, Registrar
from karu._internal.errors import StartupError
from karu.cache import MemoryStore
from karu.config import Env
from karu.queue import Job
from karu.storage import CustomDisk, Disk, MemoryDisk, StorageError
from karu.testing import TestClient


@dataclass(frozen=True, slots=True)
class _UniqueJob(Job):
    item_id: int
    unique = True

    def unique_id(self) -> str:
        return f"item:{self.item_id}"

    async def handle(self) -> None:
        return None


def test_custom_storage_driver_registration_override_and_build() -> None:
    calls: list[tuple[str, Mapping[str, Any]]] = []

    def pkg_driver(settings: Mapping[str, Any]) -> Disk:
        calls.append(("pkg", dict(settings)))
        return MemoryDisk(name="pkg")

    def app_driver(settings: Mapping[str, Any]) -> Disk:
        calls.append(("app", dict(settings)))
        return MemoryDisk(name="app")

    class _Pkg:
        def register(self, registrar: Registrar) -> None:
            registrar.storage_driver("gcs", pkg_driver)
            registrar.disk("archive", CustomDisk("gcs", {"bucket": "pkg-bucket"}))

    app = App(
        Options(
            packages=(_Pkg(),),
            storage_drivers={"gcs": app_driver},
        )
    )
    assert app.storage.has_driver("gcs")
    assert "gcs" in app.storage.driver_names()
    assert app.storage.has("archive")
    # Lazy: driver factory has not been called yet.
    assert calls == []

    # Resolving the disk invokes the app's overriding factory once and caches the disk.
    disk = app.storage.disk("archive")
    assert calls == [("app", {"bucket": "pkg-bucket"})]
    assert app.storage.disk("archive") is disk
    assert len(calls) == 1

    # On-demand build() invokes the registered factory with keyword settings.
    built = app.storage.build("gcs", bucket="adhoc")
    assert built is not disk
    assert calls[-1] == ("app", {"bucket": "adhoc"})

    with pytest.raises(StorageError, match="not registered"):
        app.storage.build("unknown")


@pytest.mark.asyncio
async def test_faking_custom_disk_never_invokes_driver_factory() -> None:
    invoked = False

    def failing_driver(settings: Mapping[str, Any]) -> Disk:
        nonlocal invoked
        invoked = True
        raise AssertionError("Driver factory must not run when disk is faked.")

    opts = Options(
        storage_drivers={"remote": failing_driver},
        disks={"archive": CustomDisk("remote", {"bucket": "prod"}, public=True)},
    )
    async with TestClient(opts) as client:
        with client.fake_disk("archive") as fake:
            await fake.put("hello.txt", b"world")
            assert await fake.get("hello.txt") == b"world"
            assert fake.public is True
        assert invoked is False


def test_unregistered_custom_disk_driver_fails_fast_at_boot() -> None:
    with pytest.raises(StartupError, match="unregistered storage driver"):
        App(Options(disks={"archive": CustomDisk("missing", {})}))


def test_non_callable_storage_driver_fails_fast_at_boot() -> None:
    with pytest.raises(StartupError, match="must be callable"):
        App(Options(storage_drivers={"bad": "not-callable"}))


@pytest.mark.asyncio
async def test_queue_cache_store_uses_named_store_instead_of_default() -> None:
    default_store = MemoryStore()
    queue_store = MemoryStore()

    opts = Options(
        cache_stores={"default": default_store, "queue_shared": queue_store},
        jobs=(_UniqueJob,),
    )
    async with (
        TestClient(
            opts,
            env={
                "QUEUE_DRIVER": "memory",
                "QUEUE_CACHE_STORE": "queue_shared",
            },
        ) as client,
        client.scope(),
    ):
        assert client.app.queue.cache is client.app.cache.use("queue_shared")
        await client.app.queue.dispatch(_UniqueJob(item_id=42))
        # Unique lock must live in queue_shared, NOT in default_store.
        assert len(queue_store._locks) > 0
        assert len(default_store._locks) == 0


def test_unknown_queue_cache_store_fails_fast_at_boot() -> None:
    from karu.config import Env

    with pytest.raises(StartupError, match="Unknown QUEUE_CACHE_STORE"):
        App(
            Options(
                env=Env({"QUEUE_CACHE_STORE": "missing"}),
                cache_stores={"default": MemoryStore()},
            )
        )

    with pytest.raises(StartupError, match="Unknown QUEUE_CACHE_STORE"):
        App(Options(env=Env({"QUEUE_CACHE_STORE": "redis"})))


def test_custom_disk_settings_with_driver_key_and_padded_names() -> None:
    seen: list[dict[str, Any]] = []

    def factory(settings: Mapping[str, Any]) -> Disk:
        seen.append(dict(settings))
        return MemoryDisk(name="r2")

    app = App(
        Options(
            storage_drivers={" r2 ": factory},
            disks={"archive": CustomDisk(" r2 ", {"driver": "s3", "bucket": "b"})},
        )
    )
    assert app.storage.has_driver("r2")
    assert app.storage.has_driver(" r2 ")
    app.storage.disk("archive")
    assert seen == [{"driver": "s3", "bucket": "b"}]

    app.storage.build("r2", driver="s3", bucket="c")
    assert seen[-1] == {"driver": "s3", "bucket": "c"}


def test_empty_cache_stores_mapping_allows_default_queue_cache_store() -> None:
    app = App(Options(cache_stores={}, env=Env({"QUEUE_CACHE_STORE": "default"})))
    assert app.queue.cache is app.cache.use("default")
