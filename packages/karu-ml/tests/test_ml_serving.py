"""CPU-only tests for karu-ml serving spine, batching, registry, artifacts, and fakes."""

from __future__ import annotations

import asyncio
import hashlib
import stat
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import karu
import pytest
from karu.config.env import Env
from karu.storage import MemoryDisk
from karu.testing import RecordingTracer, TestClient

from karu_ml import (
    ArtifactVerificationError,
    InferenceOutputMismatchError,
    InferencePool,
    MicroBatcher,
    MLModels,
    MLPackage,
    ModelLease,
    ModelNotFoundError,
    ModelNotReadyError,
    ModelOverloadedError,
    ModelRegistry,
    ModelSpec,
    fake_ml,
    stage_artifact,
    verify_onnx_external_data_paths,
)

# ---------------------------------------------------------------------------
# InferencePool
# ---------------------------------------------------------------------------


async def test_inference_pool_bounds_workers_and_rejects_overload_with_503() -> None:
    gate = threading.Event()
    started = threading.Event()
    active = 0
    peak = 0
    lock = threading.Lock()

    def slow_fn(x: int) -> int:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        started.set()
        gate.wait(timeout=2.0)
        with lock:
            active -= 1
        return x * 2

    async with InferencePool(max_workers=1, max_queued=1) as pool:
        t1 = asyncio.create_task(pool.submit(slow_fn, 10))
        await asyncio.to_thread(started.wait, 2.0)
        t2 = asyncio.create_task(pool.submit(slow_fn, 20))
        await asyncio.sleep(0.01)

        with pytest.raises(ModelOverloadedError) as exc_info:
            await pool.submit(slow_fn, 30)
        assert exc_info.value.status_code == 503

        gate.set()
        assert await t1 == 20
        assert await t2 == 40
        assert peak == 1
        assert pool.in_flight == 0


async def test_inference_pool_timeout_and_non_blocking_shutdown() -> None:
    blocker = threading.Event()

    def stuck() -> str:
        blocker.wait(timeout=2.0)
        return "done"

    pool = InferencePool(max_workers=1, max_queued=2, shutdown_timeout=0.05)
    with pytest.raises(TimeoutError):
        await pool.submit(stuck, timeout=0.03)

    t0 = time.monotonic()
    await pool.shutdown(timeout=0.05)
    elapsed = time.monotonic() - t0
    assert elapsed < 0.5
    assert pool.is_closed

    with pytest.raises(ModelOverloadedError):
        await pool.submit(lambda: 1)

    blocker.set()


async def test_inference_pool_emits_tracing_span() -> None:
    tracer = RecordingTracer()
    app = karu.App(karu.Options(tracer=tracer))
    async with app, app.scope(), InferencePool(max_workers=1, max_queued=2) as pool:
        out = await pool.submit(
            lambda x: x + 1,
            41,
            span_name="ml.predict:adder",
            span_attrs={"ml.model": "adder"},
        )
        assert out == 42

    span_names = [s.name for s in tracer.spans]
    assert "ml.predict:adder" in span_names


# ---------------------------------------------------------------------------
# MicroBatcher
# ---------------------------------------------------------------------------


async def test_micro_batcher_coalesces_concurrent_requests() -> None:
    seen_batches: list[list[int]] = []

    def batch_double(items: Sequence[int]) -> list[int]:
        seen_batches.append(list(items))
        return [x * 2 for x in items]

    async with MicroBatcher[int, int](
        batch_double,
        max_batch_size=4,
        max_wait_ms=25.0,
    ) as batcher:
        results = await asyncio.gather(
            batcher.submit(1),
            batcher.submit(2),
            batcher.submit(3),
            batcher.submit(4),
        )

    assert results == [2, 4, 6, 8]
    assert seen_batches == [[1, 2, 3, 4]]


async def test_micro_batcher_evicts_cancelled_and_expired_callers_pre_dispatch() -> None:
    seen_batches: list[list[str]] = []

    def echo_batch(items: Sequence[str]) -> list[str]:
        seen_batches.append(list(items))
        return [f"ok:{x}" for x in items]

    async with MicroBatcher[str, str](
        echo_batch,
        max_batch_size=4,
        max_wait_ms=40.0,
    ) as batcher:
        t_cancel = asyncio.create_task(batcher.submit("cancelled"))
        t_expire = asyncio.create_task(batcher.submit("expired", timeout=0.01))
        t_keep = asyncio.create_task(batcher.submit("keep"))

        await asyncio.sleep(0.002)
        t_cancel.cancel()

        with pytest.raises(asyncio.CancelledError):
            await t_cancel
        with pytest.raises(TimeoutError):
            await t_expire
        assert await t_keep == "ok:keep"

    assert seen_batches == [["keep"]]


async def test_micro_batcher_shields_post_dispatch_cancellation() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_batch(items: Sequence[str]) -> list[str]:
        started.set()
        await release.wait()
        return [f"res:{x}" for x in items]

    async with MicroBatcher[str, str](
        slow_batch,
        max_batch_size=2,
        max_wait_ms=20.0,
    ) as batcher:
        t1 = asyncio.create_task(batcher.submit("a"))
        t2 = asyncio.create_task(batcher.submit("b"))
        await started.wait()

        t1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t1

        release.set()
        assert await t2 == "res:b"


async def test_micro_batcher_isolates_per_item_exceptions() -> None:
    def partial_fail(items: Sequence[int]) -> list[Any]:
        return [ValueError(f"bad:{x}") if x < 0 else x * 10 for x in items]

    async with MicroBatcher[int, int](
        partial_fail,
        max_batch_size=3,
        max_wait_ms=20.0,
    ) as batcher:
        results = await asyncio.gather(
            batcher.submit(2),
            batcher.submit(-1),
            batcher.submit(5),
            return_exceptions=True,
        )

    assert results[0] == 20
    assert isinstance(results[1], ValueError)
    assert str(results[1]) == "bad:-1"
    assert results[2] == 50


async def test_micro_batcher_rejects_output_length_mismatch() -> None:
    def broken_batch(items: Sequence[int]) -> list[int]:
        return [items[0]]  # Always returns 1 item even for a batch of 2.

    async with MicroBatcher[int, int](
        broken_batch,
        max_batch_size=2,
        max_wait_ms=20.0,
    ) as batcher:
        results = await asyncio.gather(
            batcher.submit(1),
            batcher.submit(2),
            return_exceptions=True,
        )

    assert all(isinstance(r, InferenceOutputMismatchError) for r in results)


async def test_micro_batcher_enforces_backpressure_and_clean_context() -> None:
    seen_units: list[Any] = []
    started = asyncio.Event()
    release = asyncio.Event()

    async def inspect_batch(items: Sequence[int]) -> list[int]:
        seen_units.append(karu.current_unit())
        started.set()
        await release.wait()
        return list(items)

    app = karu.App()
    async with (
        app,
        MicroBatcher[int, int](
            inspect_batch,
            max_batch_size=1,
            max_wait_ms=0.0,
            max_queued=1,
        ) as batcher,
        app.scope() as req_unit,
    ):
        t1 = asyncio.create_task(batcher.submit(1))
        await started.wait()

        with pytest.raises(ModelOverloadedError) as exc_info:
            await batcher.submit(2)
        assert exc_info.value.status_code == 503

        release.set()
        assert await t1 == 1
        assert seen_units == [None]
        assert karu.current_unit() is req_unit


# ---------------------------------------------------------------------------
# ModelRegistry & MLPackage
# ---------------------------------------------------------------------------


async def test_registry_load_modes_and_readiness() -> None:
    bg_release = asyncio.Event()
    lazy_loads = 0

    async def bg_loader() -> Any:
        await bg_release.wait()
        return lambda x: f"bg:{x}"

    def lazy_loader() -> Any:
        nonlocal lazy_loads
        lazy_loads += 1
        return lambda x: f"lazy:{x}"

    registry = ModelRegistry(
        (
            ModelSpec(name="eager_m", loader=lambda: lambda x: x + 1, load_mode="eager"),
            ModelSpec(name="bg_m", loader=bg_loader, load_mode="background"),
            ModelSpec(name="lazy_m", loader=lazy_loader, load_mode="lazy"),
        )
    )
    await registry.startup(serving=True)
    try:
        assert registry.status("eager_m") == "ok"
        assert registry.status("bg_m") == "loading"
        assert registry.status("lazy_m") == "unloaded"
        assert registry.readiness_status() == "loading"
        assert registry.check_readiness() is False

        assert await registry.predict("eager_m", 5) == 6
        with pytest.raises(ModelNotReadyError):
            await registry.predict("bg_m", "hi")

        bg_release.set()
        for _ in range(50):
            if registry.status("bg_m") == "ok":
                break
            await asyncio.sleep(0.005)

        assert registry.status("bg_m") == "ok"
        assert registry.readiness_status() == "ok"
        assert registry.check_readiness() is True
        assert await registry.predict("bg_m", "hi") == "bg:hi"

        assert lazy_loads == 0
        assert await registry.predict("lazy_m", "first") == "lazy:first"
        assert await registry.predict("lazy_m", "second") == "lazy:second"
        assert lazy_loads == 1

        with pytest.raises(ModelNotFoundError):
            await registry.predict("missing", 1)
    finally:
        await registry.shutdown()


async def test_registry_background_error_sets_readiness_error() -> None:
    async def failing_loader() -> Any:
        raise RuntimeError("corrupt weights")

    registry = ModelRegistry(
        (ModelSpec(name="broken", loader=failing_loader, load_mode="background"),)
    )
    await registry.startup(serving=True)
    try:
        for _ in range(50):
            if registry.status("broken") == "error":
                break
            await asyncio.sleep(0.005)
        assert registry.status("broken") == "error"
        assert registry.readiness_status() == "error"
        assert registry.check_readiness() is False
        with pytest.raises(ModelNotReadyError):
            await registry.predict("broken", 1)
    finally:
        await registry.shutdown()


async def test_registry_process_role_scoping() -> None:
    specs = (
        ModelSpec(name="always", loader=lambda: lambda x: x, load_mode="eager"),
        ModelSpec(
            name="web_only",
            loader=lambda: lambda x: x,
            load_mode="eager",
            groups=("serve",),
        ),
        ModelSpec(
            name="gpu_only",
            loader=lambda: lambda x: x,
            load_mode="eager",
            groups=("gpu",),
        ),
    )

    # CLI / non-serving without KARU_ML_GROUPS skips serve & gpu models.
    cli_reg = ModelRegistry(specs, env=Env({}))
    await cli_reg.startup(serving=False)
    assert cli_reg.status("always") == "ok"
    assert cli_reg.status("web_only") == "skipped"
    assert cli_reg.status("gpu_only") == "skipped"
    with pytest.raises(ModelNotReadyError):
        await cli_reg.predict("web_only", 1)
    await cli_reg.shutdown()

    # Serving process activates serve group.
    web_reg = ModelRegistry(specs, env=Env({}))
    await web_reg.startup(serving=True)
    assert web_reg.status("web_only") == "ok"
    assert web_reg.status("gpu_only") == "skipped"
    await web_reg.shutdown()

    # Explicit KARU_ML_GROUPS overrides role detection.
    gpu_reg = ModelRegistry(specs, env=Env({"KARU_ML_GROUPS": "gpu"}))
    await gpu_reg.startup(serving=False)
    assert gpu_reg.status("always") == "ok"
    assert gpu_reg.status("web_only") == "skipped"
    assert gpu_reg.status("gpu_only") == "ok"
    await gpu_reg.shutdown()


async def test_model_lease_drains_before_unloader_on_shutdown() -> None:
    unloaded: list[str] = []
    lease = ModelLease("dummy")
    model = lease.acquire()
    assert model == "dummy"
    assert lease.active_refs == 1

    lease.begin_unload()
    with pytest.raises(ModelNotReadyError):
        lease.acquire()

    async def release_soon() -> None:
        await asyncio.sleep(0.02)
        lease.release()

    release_task = asyncio.create_task(release_soon())
    assert await lease.wait_drained(timeout=1.0) is True
    await release_task
    assert lease.active_refs == 0

    registry = ModelRegistry(
        (
            ModelSpec(
                name="clean",
                loader=lambda: "resource",
                predict_fn=lambda m, x: f"{m}:{x}",
                unloader=lambda m: unloaded.append(m),
                load_mode="eager",
            ),
        )
    )
    await registry.startup(serving=True)
    assert await registry.predict_batch("clean", [1, 2]) == ["resource:1", "resource:2"]
    await registry.shutdown()
    assert unloaded == ["resource"]


async def test_ml_package_integrates_with_karu_app_and_builder() -> None:
    def register_extra(r: karu.Registrar) -> None:
        karu.builder(r, MLModels).register(
            ModelSpec(
                name="extra",
                loader=lambda: lambda x: x * 3,
                load_mode="eager",
            )
        )

    app = karu.App(
        karu.Options(
            packages=(
                MLPackage(
                    models=(
                        ModelSpec(
                            name="base",
                            loader=lambda: lambda x: x + 10,
                            load_mode="eager",
                        ),
                    ),
                ),
            ),
            register=register_extra,
        )
    )

    async with app:
        registry = app.services_of(ModelRegistry)
        assert await registry.predict("base", 5) == 15
        assert await registry.predict("extra", 5) == 15
        assert registry.readiness()["status"] == "ok"


# ---------------------------------------------------------------------------
# Artifact staging & ONNX external data path verification
# ---------------------------------------------------------------------------


async def test_stage_artifact_verifies_sha256_permissions_and_rejects_tamper() -> None:
    disk = MemoryDisk()
    payload = b"onnx-model-bytes-v1"
    good_sha = hashlib.sha256(payload).hexdigest()
    await disk.put("models/v1/model.onnx", payload)

    staged = await stage_artifact(
        disk,
        "models/v1/model.onnx",
        expected_sha256=good_sha,
        allowed_disks=("models",),
        disk_name="models",
    )
    try:
        assert staged.path.read_bytes() == payload
        assert staged.sha256 == good_sha
        assert staged.size == len(payload)
        assert stat.S_IMODE(staged.path.stat().st_mode) == 0o600
        assert stat.S_IMODE(staged.directory.stat().st_mode) == 0o700
        staging_dir = staged.directory
    finally:
        staged.cleanup()
    assert not staging_dir.exists()

    # Tampered / mismatched SHA-256 must fail and leave no staged files.
    with pytest.raises(ArtifactVerificationError, match="SHA-256 mismatch"):
        await stage_artifact(disk, "models/v1/model.onnx", expected_sha256="0" * 64)

    # max_bytes rejection.
    with pytest.raises(ArtifactVerificationError, match="max_bytes"):
        await stage_artifact(
            disk,
            "models/v1/model.onnx",
            expected_sha256=good_sha,
            max_bytes=4,
        )

    # Disallowed disk rejection.
    with pytest.raises(ArtifactVerificationError, match="not allowed"):
        await stage_artifact(
            disk,
            "models/v1/model.onnx",
            expected_sha256=good_sha,
            allowed_disks=("models",),
            disk_name="uploads",
        )

    # Traversal path rejection.
    with pytest.raises(ArtifactVerificationError, match="Unsafe artifact path"):
        await stage_artifact(disk, "../secret.onnx", expected_sha256=good_sha)


def test_verify_onnx_external_data_paths_blocks_symlinks_and_traversal(tmp_path: Path) -> None:
    weights = tmp_path / "weights.bin"
    weights.write_bytes(b"1234")
    outside = tmp_path.parent / "outside-secret.bin"
    outside.write_bytes(b"secret")
    link = tmp_path / "escape.bin"
    link.symlink_to(outside)

    verified = verify_onnx_external_data_paths(tmp_path, ["weights.bin"])
    assert verified == (weights.resolve(),)

    with pytest.raises(ArtifactVerificationError, match="Symlink"):
        verify_onnx_external_data_paths(tmp_path, ["escape.bin"])

    with pytest.raises(ArtifactVerificationError, match="Unsafe ONNX"):
        verify_onnx_external_data_paths(tmp_path, ["../outside-secret.bin"])


# ---------------------------------------------------------------------------
# fake_ml / MLFake
# ---------------------------------------------------------------------------


async def test_fake_ml_records_predictions_and_enforces_entry() -> None:
    app = karu.App(
        karu.Options(
            packages=(
                MLPackage(
                    models=(
                        ModelSpec(
                            name="clf",
                            loader=lambda: lambda x: "real",
                            load_mode="lazy",
                        ),
                    ),
                ),
            ),
        )
    )

    async with app:
        client = TestClient(app)
        registry = app.services_of(ModelRegistry)

        unentered = fake_ml(app, {"clf": "stub"})
        with pytest.raises(RuntimeError, match="was never entered"):
            unentered.assert_nothing_predicted()

        with fake_ml(client, {"clf": lambda x: f"fake:{x}"}) as ml:
            ml.assert_nothing_predicted()
            assert await registry.predict("clf", "hello") == "fake:hello"
            assert await registry.predict_batch("clf", ["a", "b"]) == ["fake:a", "fake:b"]
            ml.assert_predicted("clf", times=2)
            ml.assert_not_predicted("other")
            assert len(ml.recorded) == 2
            assert ml.recorded[0].payload == "hello"
            assert ml.recorded[1].is_batch is True

        # Real registry is restored after exiting the fake.
        assert await registry.predict("clf", "hello") == "real"


# ---------------------------------------------------------------------------
# Regression tests for REVIEW.md findings
# ---------------------------------------------------------------------------


async def test_lease_not_released_early_on_timeout_and_skips_unloader_when_undrained() -> None:
    started = threading.Event()
    release = threading.Event()
    unloaded: list[str] = []

    def slow_predict(model: str, payload: int) -> int:
        started.set()
        release.wait(timeout=2.0)
        return payload

    registry = ModelRegistry(
        (
            ModelSpec(
                name="native",
                loader=lambda: "handle",
                predict_fn=slow_predict,
                unloader=lambda m: unloaded.append(m),
                load_mode="eager",
                max_workers=1,
            ),
        )
    )
    await registry.startup(serving=True)

    with pytest.raises(TimeoutError):
        await registry.predict("native", 1, timeout=0.03)

    await asyncio.to_thread(started.wait, 2.0)
    # Shutdown times out while native thread is still inside inference: unloader must NOT run.
    await registry.shutdown(timeout=0.05)
    assert unloaded == []
    release.set()


async def test_cancelled_lazy_load_resets_status_to_unloaded() -> None:
    started = asyncio.Event()
    allow_finish = asyncio.Event()
    attempts = 0

    async def slow_loader() -> Any:
        nonlocal attempts
        attempts += 1
        started.set()
        if attempts == 1:
            await allow_finish.wait()
        return lambda x: f"ok:{x}"

    registry = ModelRegistry((ModelSpec(name="lazy_cancel", loader=slow_loader, load_mode="lazy"),))
    await registry.startup(serving=True)
    try:
        task = asyncio.create_task(registry.predict("lazy_cancel", "a"))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert registry.status("lazy_cancel") == "unloaded"
        assert await registry.predict("lazy_cancel", "b") == "ok:b"
        assert registry.status("lazy_cancel") == "ok"
    finally:
        await registry.shutdown()


async def test_sync_loader_and_unloader_run_off_event_loop_thread() -> None:
    loop_thread = threading.current_thread()
    loader_threads: list[threading.Thread] = []
    unloader_threads: list[threading.Thread] = []

    def sync_loader() -> Any:
        loader_threads.append(threading.current_thread())
        return lambda x: x

    def sync_unloader(model: Any) -> None:
        del model
        unloader_threads.append(threading.current_thread())

    registry = ModelRegistry(
        (
            ModelSpec(
                name="offloaded",
                loader=sync_loader,
                unloader=sync_unloader,
                load_mode="eager",
            ),
        )
    )
    await registry.startup(serving=True)
    await registry.shutdown()

    assert loader_threads and loader_threads[0] is not loop_thread
    assert unloader_threads and unloader_threads[0] is not loop_thread


async def test_failed_model_503_does_not_leak_raw_exception_detail() -> None:
    async def secret_failing_loader() -> Any:
        raise RuntimeError("secret-internal-path=/srv/private/weights.bin")

    registry = ModelRegistry(
        (ModelSpec(name="secret_err", loader=secret_failing_loader, load_mode="background"),)
    )
    await registry.startup(serving=True)
    try:
        for _ in range(50):
            if registry.status("secret_err") == "error":
                break
            await asyncio.sleep(0.005)
        with pytest.raises(ModelNotReadyError) as exc_info:
            await registry.predict("secret_err", 1)
        assert "secret-internal-path" not in str(exc_info.value)
        assert "failed to load" in str(exc_info.value)
    finally:
        await registry.shutdown()


async def test_registry_env_does_not_fall_back_to_os_environ(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KARU_ML_GROUPS", "gpu")
    spec = ModelSpec(
        name="gpu_only",
        loader=lambda: lambda x: x,
        load_mode="eager",
        groups=("gpu",),
    )

    isolated = ModelRegistry((spec,), env=Env({}))
    await isolated.startup(serving=False)
    assert isolated.status("gpu_only") == "skipped"
    await isolated.shutdown()


async def test_micro_batcher_pre_dispatch_cancel_releases_slot_immediately() -> None:
    def echo(items: Sequence[int]) -> list[int]:
        return [x * 2 for x in items]

    async with MicroBatcher[int, int](
        echo,
        max_batch_size=2,
        max_wait_ms=100.0,
        max_queued=1,
    ) as batcher:
        t1 = asyncio.create_task(batcher.submit(1))
        await asyncio.sleep(0.002)
        t1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t1

        # Slot must be freed immediately; submitting a replacement must NOT raise 503.
        assert batcher.in_flight == 0
        assert await batcher.submit(21) == 42


async def test_nits_not_found_subclass_and_non_sequence_batch_return() -> None:
    from karu.errors import NotFoundError

    assert isinstance(ModelNotFoundError("missing"), NotFoundError)

    def bad_return(items: Sequence[int]) -> Any:
        del items
        return None  # Not iterable / sized.

    async with MicroBatcher[int, int](
        bad_return,
        max_batch_size=1,
        max_wait_ms=0.0,
    ) as batcher:
        with pytest.raises(TypeError):
            await batcher.submit(1, timeout=1.0)
