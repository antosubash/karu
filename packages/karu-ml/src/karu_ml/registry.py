"""Model specification, lifecycle-managed registry, leases, and readiness reporting."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import inspect
import logging
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from karu_ml._spec import (
    LoadMode,
    MLInterceptor,
    MLModels,
    ModelLease,
    ModelSpec,
    ModelStatus,
    ReadinessStatus,
)
from karu_ml.batcher import MicroBatcher
from karu_ml.errors import (
    InferenceOutputMismatchError,
    ModelNotFoundError,
    ModelNotReadyError,
)
from karu_ml.pool import InferencePool

__all__ = [
    "LoadMode",
    "MLInterceptor",
    "MLModels",
    "ModelLease",
    "ModelRegistry",
    "ModelSpec",
    "ModelStatus",
    "ReadinessStatus",
]


@dataclass(slots=True)
class _ModelEntry:
    spec: ModelSpec[Any, Any]
    status: ModelStatus = "unloaded"
    lease: ModelLease | None = None
    pool: InferencePool | None = None
    batcher: MicroBatcher[Any, Any] | None = None
    load_task: asyncio.Task[None] | None = None
    error: Exception | None = None
    lock: asyncio.Lock | None = None


def _parse_groups(raw: str | None) -> frozenset[str] | None:
    if raw is None:
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    return frozenset(part.strip() for part in stripped.split(",") if part.strip())


def _call_model_single(spec: ModelSpec[Any, Any], model: Any, payload: Any) -> Any:
    if spec.predict_fn is not None:
        return spec.predict_fn(model, payload)
    if callable(model):
        return model(payload)
    raise TypeError(f"Model {spec.name!r} is not callable and no predict_fn was provided.")


def _call_model_batch(
    spec: ModelSpec[Any, Any],
    model: Any,
    items: Sequence[Any],
) -> Sequence[Any]:
    if spec.batch_fn is not None:
        return spec.batch_fn(model, items)
    return [_call_model_single(spec, model, item) for item in items]


class ModelRegistry:
    """Lifecycle-managed registry for model loading, readiness, and bounded inference."""

    def __init__(
        self,
        models: MLModels | Sequence[ModelSpec[Any, Any]] = (),
        *,
        env: Any = None,
        app: Any = None,
        shutdown_timeout: float = 5.0,
    ) -> None:
        self._builder = models if isinstance(models, MLModels) else None
        self._static_specs = () if isinstance(models, MLModels) else tuple(models)
        self._env = env
        self._app = app
        self._shutdown_timeout = shutdown_timeout
        self._entries: dict[str, _ModelEntry] = {}
        self._interceptor: MLInterceptor | None = None
        self._sync_entries()

    def _sync_entries(self) -> None:
        specs = self._builder.specs() if self._builder is not None else self._static_specs
        for spec in specs:
            key = spec.name.strip()
            if key not in self._entries:
                self._entries[key] = _ModelEntry(spec=spec)

    def bind_app(self, app: Any) -> None:
        """Associate the owning Karu App for tracing context and serving-role detection."""
        self._app = app

    @property
    def interceptor(self) -> MLInterceptor | None:
        return self._interceptor

    def set_interceptor(self, hook: MLInterceptor | None) -> None:
        self._interceptor = hook

    def _read_groups_env(self) -> str | None:
        if self._env is not None:
            getter = getattr(self._env, "get", None)
            if callable(getter):
                val = getter("KARU_ML_GROUPS")
                return val if isinstance(val, str) else None
            if isinstance(self._env, Mapping):
                raw = self._env.get("KARU_ML_GROUPS")
                return raw if isinstance(raw, str) else None
            return None
        return os.environ.get("KARU_ML_GROUPS")

    def active_groups(self, *, serving: bool | None = None) -> frozenset[str]:
        """Return active process-role groups from ``KARU_ML_GROUPS`` or ``app.serving``."""
        configured = _parse_groups(self._read_groups_env())
        if configured is not None:
            return configured
        is_serving = bool(getattr(self._app, "serving", False)) if serving is None else serving
        return frozenset({"serve"}) if is_serving else frozenset()

    def is_model_active(
        self,
        spec: ModelSpec[Any, Any],
        *,
        serving: bool | None = None,
    ) -> bool:
        """Return True when ``spec`` belongs to this process's active groups."""
        if not spec.groups:
            return True
        return bool(self.active_groups(serving=serving).intersection(spec.groups))

    async def startup(self, *, serving: bool | None = None) -> None:
        """Initialize registered models according to their ``groups`` and ``load_mode``."""
        self._sync_entries()
        loop = asyncio.get_running_loop()

        for entry in self._entries.values():
            if not self.is_model_active(entry.spec, serving=serving):
                entry.status = "skipped"
                continue

            mode = entry.spec.load_mode
            if mode == "eager":
                await self._load_entry(entry)
            elif mode == "background":
                entry.status = "loading"
                entry.load_task = loop.create_task(
                    self._background_load(entry),
                    context=contextvars.Context(),
                )
            else:
                entry.status = "unloaded"

    async def _background_load(self, entry: _ModelEntry) -> None:
        try:
            await self._load_entry(entry)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Error and status="error" are already recorded on entry.
            return

    async def _load_entry(self, entry: _ModelEntry) -> ModelLease:
        if entry.lock is None:
            entry.lock = asyncio.Lock()
        async with entry.lock:
            if entry.lease is not None and entry.status == "ok":
                return entry.lease

            entry.status = "loading"
            entry.error = None
            spec = entry.spec
            try:
                if inspect.iscoroutinefunction(spec.loader):
                    loaded = await spec.loader()
                else:
                    loaded = await asyncio.to_thread(spec.loader)
                    if inspect.isawaitable(loaded):
                        loaded = await loaded
                pool = InferencePool(
                    max_workers=spec.max_workers,
                    max_queued=spec.max_queued,
                    default_timeout=spec.timeout,
                    shutdown_timeout=self._shutdown_timeout,
                    thread_name_prefix=f"karu-ml-{spec.name}",
                )
                lease = ModelLease(loaded)
                batcher: MicroBatcher[Any, Any] | None = None
                if spec.batch_fn is not None or spec.batch_size > 1:
                    batcher = MicroBatcher(
                        lambda batch, _spec=spec, _model=loaded: _call_model_batch(
                            _spec, _model, batch
                        ),
                        max_batch_size=max(spec.batch_size, 1),
                        max_wait_ms=spec.batch_wait_ms,
                        max_queued=max(spec.max_workers + spec.max_queued, 1),
                        pool=pool,
                        model_name=spec.name,
                        timeout=spec.timeout,
                        app=self._app,
                    )
                entry.lease = lease
                entry.pool = pool
                entry.batcher = batcher
                entry.status = "ok"
                return lease
            except Exception as exc:
                entry.status = "error"
                entry.error = exc
                raise
            except BaseException:
                entry.status = "unloaded"
                raise

    def _warn_undrained_lease(self, model_name: str, active_refs: int) -> None:
        logger = getattr(self._app, "logger", None)
        warn_fn = getattr(logger, "warning", None)
        if callable(warn_fn):
            warn_fn(
                "ml.shutdown.lease_not_drained",
                model=model_name,
                active_refs=active_refs,
            )
            return
        logging.getLogger("karu_ml").warning(
            "Model %r still has %d active inference lease(s) after shutdown timeout; "
            "skipping unloader.",
            model_name,
            active_refs,
        )

    async def shutdown(self, *, timeout: float | None = None) -> None:
        """Cancel background loads, drain active leases and pools, and run model unloaders."""
        wait_timeout = self._shutdown_timeout if timeout is None else timeout
        for entry in self._entries.values():
            if entry.load_task is not None and not entry.load_task.done():
                entry.load_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await entry.load_task
            entry.load_task = None

            if entry.lease is not None:
                entry.lease.begin_unload()

            if entry.batcher is not None:
                await entry.batcher.shutdown(timeout=wait_timeout)
                entry.batcher = None

            if entry.lease is not None:
                drained = await entry.lease.wait_drained(timeout=wait_timeout)
                if not drained:
                    self._warn_undrained_lease(entry.spec.name, entry.lease.active_refs)
                elif entry.spec.unloader is not None:
                    unloader = entry.spec.unloader
                    if inspect.iscoroutinefunction(unloader):
                        await unloader(entry.lease.model)
                    else:
                        res = await asyncio.to_thread(unloader, entry.lease.model)
                        if inspect.isawaitable(res):
                            await res
                entry.lease = None

            if entry.pool is not None:
                await entry.pool.shutdown(timeout=wait_timeout)
                entry.pool = None

            entry.status = "unloaded"
            entry.error = None

    def _get_entry(self, name: str) -> _ModelEntry:
        self._sync_entries()
        entry = self._entries.get(name)
        if entry is None:
            raise ModelNotFoundError(f"ML model {name!r} is not registered.")
        return entry

    def status(self, name: str) -> ModelStatus:
        """Return the lifecycle status of model ``name``."""
        return self._get_entry(name).status

    def model_statuses(self) -> dict[str, ModelStatus]:
        """Return a snapshot mapping every registered model name to its status."""
        self._sync_entries()
        return {name: entry.status for name, entry in self._entries.items()}

    def readiness_status(self) -> ReadinessStatus:
        """Return aggregate readiness: ``'error'`` > ``'loading'`` > ``'ok'``."""
        self._sync_entries()
        has_loading = False
        for entry in self._entries.values():
            if entry.status == "error":
                return "error"
            if entry.status == "loading":
                has_loading = True
        return "loading" if has_loading else "ok"

    def readiness(self) -> dict[str, Any]:
        """Return structured readiness details for health/readiness endpoints."""
        return {
            "status": self.readiness_status(),
            "models": self.model_statuses(),
        }

    def check_readiness(self) -> bool:
        """Return True when all active non-lazy models are ready (status ``'ok'``)."""
        return self.readiness_status() == "ok"

    async def _acquire_ready_entry(self, name: str) -> tuple[_ModelEntry, ModelLease, Any]:
        entry = self._get_entry(name)
        if entry.status == "skipped":
            raise ModelNotReadyError(f"Model {name!r} is not enabled for this process role.")
        if entry.status == "loading":
            raise ModelNotReadyError(f"Model {name!r} is still loading.")
        if entry.status == "error":
            raise ModelNotReadyError(f"Model {name!r} failed to load.")
        if entry.status == "unloaded":
            if entry.spec.load_mode == "lazy":
                await self._load_entry(entry)
            else:
                raise ModelNotReadyError(f"Model {name!r} is not loaded.")

        lease = entry.lease
        if lease is None:
            raise ModelNotReadyError(f"Model {name!r} has no active lease.")
        model = lease.acquire()
        return entry, lease, model

    async def predict(
        self,
        name: str,
        payload: Any,
        *,
        timeout: float | None = None,
    ) -> Any:
        """Run a single prediction against registered model ``name``."""
        if self._interceptor is not None:
            return await self._interceptor(name, payload, False)

        entry, lease, model = await self._acquire_ready_entry(name)
        if entry.batcher is not None:
            return await entry.batcher.submit(
                payload,
                timeout=timeout,
                on_complete=lease.release,
            )
        pool = entry.pool
        if pool is None:
            lease.release()
            raise ModelNotReadyError(f"Model {name!r} pool is not initialized.")
        return await pool.submit(
            _call_model_single,
            entry.spec,
            model,
            payload,
            timeout=timeout,
            span_name=f"ml.predict:{name}",
            span_attrs={"ml.model": name},
            on_complete=lease.release,
        )

    async def predict_batch(
        self,
        name: str,
        items: Sequence[Any],
        *,
        timeout: float | None = None,
    ) -> list[Any]:
        """Run a caller-supplied batch prediction against registered model ``name``."""
        if self._interceptor is not None:
            result = await self._interceptor(name, items, True)
            return list(result)

        if not items:
            return []

        entry, lease, model = await self._acquire_ready_entry(name)
        pool = entry.pool
        if pool is None:
            lease.release()
            raise ModelNotReadyError(f"Model {name!r} pool is not initialized.")
        outputs = await pool.submit(
            _call_model_batch,
            entry.spec,
            model,
            items,
            timeout=timeout,
            span_name=f"ml.predict_batch:{name}",
            span_attrs={"ml.model": name, "ml.batch.size": len(items)},
            on_complete=lease.release,
        )
        if len(outputs) != len(items):
            raise InferenceOutputMismatchError(
                f"Model {name!r} returned {len(outputs)} outputs for {len(items)} inputs."
            )
        return list(outputs)
