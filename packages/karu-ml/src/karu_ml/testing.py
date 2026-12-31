"""Instance-scoped MLFake for recording and stubbing model predictions in Karu tests."""

from __future__ import annotations

import inspect
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from karu.testing import Fake, track

from karu_ml.errors import ModelNotFoundError
from karu_ml.registry import MLInterceptor, ModelRegistry

__all__ = ["MLFake", "RecordedPrediction", "fake_ml"]


@dataclass(frozen=True, slots=True)
class RecordedPrediction:
    """One prediction call recorded by :class:`MLFake`."""

    model: str
    payload: Any
    result: Any
    is_batch: bool = False


class MLFake(Fake):
    """Swap a :class:`ModelRegistry`'s execution with deterministic test overrides."""

    reads = ("recorded",)

    def __init__(
        self,
        registry: ModelRegistry,
        overrides: Mapping[str, Any] | None = None,
    ) -> None:
        self._registry = registry
        self._overrides: dict[str, Any] = dict(overrides) if overrides else {}
        self._recorded: list[RecordedPrediction] = []
        self._previous: list[MLInterceptor | None] = []

    @property
    def recorded(self) -> list[RecordedPrediction]:
        """All predictions recorded while this fake was active."""
        return self._recorded

    def stub(self, model: str, handler: Any) -> MLFake:
        """Add or replace a stub response, callable, or exception for ``model``."""
        self._overrides[model] = handler
        return self

    def _install(self) -> None:
        self._previous.append(self._registry.interceptor)
        self._registry.set_interceptor(self._handle)

    def _uninstall(self) -> None:
        if self._previous:
            self._registry.set_interceptor(self._previous.pop())

    async def _eval_override(self, model: str, payload: Any) -> Any:
        if model not in self._overrides:
            raise ModelNotFoundError(f"No fake_ml override configured for model {model!r}.")
        override = self._overrides[model]
        if isinstance(override, Exception):
            raise override
        if callable(override):
            res = override(payload)
            return await res if inspect.isawaitable(res) else res
        return override

    async def _handle(self, model: str, payload: Any, is_batch: bool) -> Any:
        if is_batch:
            items: Sequence[Any] = payload
            results = [await self._eval_override(model, item) for item in items]
            self._recorded.append(
                RecordedPrediction(model=model, payload=tuple(items), result=results, is_batch=True)
            )
            return results
        result = await self._eval_override(model, payload)
        self._recorded.append(
            RecordedPrediction(model=model, payload=payload, result=result, is_batch=False)
        )
        return result

    def assert_predicted(self, model: str, *, times: int | None = None) -> None:
        """Assert that ``model`` was predicted (optionally an exact number of ``times``)."""
        matches = [rec for rec in self._recorded if rec.model == model]
        if times is None:
            if not matches:
                raise AssertionError(f"Expected model {model!r} to be predicted, but it was not.")
            return
        if len(matches) != times:
            raise AssertionError(
                f"Expected model {model!r} to be predicted {times} time(s), "
                f"but it was predicted {len(matches)} time(s)."
            )

    def assert_not_predicted(self, model: str) -> None:
        """Assert that ``model`` was never predicted."""
        matches = [rec for rec in self._recorded if rec.model == model]
        if matches:
            raise AssertionError(
                f"Expected model {model!r} not to be predicted, "
                f"but it was predicted {len(matches)} time(s)."
            )

    def assert_nothing_predicted(self) -> None:
        """Assert that no model predictions were made."""
        if self._recorded:
            models = [rec.model for rec in self._recorded]
            raise AssertionError(
                f"Expected no predictions, but recorded {len(self._recorded)}: {models}."
            )


def fake_ml(
    app_or_client: Any,
    overrides: Mapping[str, Any] | None = None,
) -> MLFake:
    """Create a tracked :class:`MLFake` for an ``App`` or ``TestClient``."""
    app = getattr(app_or_client, "app", app_or_client)
    registry = app.services_of(ModelRegistry)
    fake = MLFake(registry, overrides=overrides)
    return track(app_or_client, fake, "fake_ml")
