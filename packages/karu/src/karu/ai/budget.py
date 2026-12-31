"""Per-scope token budget capability and usage event for Pydantic AI agents."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from pydantic_ai.capabilities import AbstractCapability

from karu import dates
from karu._internal.scope import require_app
from karu.ai._support import AIError
from karu.event import dispatch

if TYPE_CHECKING:
    from pydantic_ai import RunContext
    from pydantic_ai.agent import AgentRunResult

__all__ = ["AIUsageRecorded", "TokenBudget", "TokenBudgetExceededError"]


@dataclass(frozen=True, slots=True)
class AIUsageRecorded:
    """Dispatched after an agent run completes under ``TokenBudget`` (no prompts or secrets)."""

    agent: str
    model: str
    scope: str
    input_tokens: int
    output_tokens: int
    total_tokens: int
    recorded_at: datetime


class TokenBudgetExceededError(AIError):
    """Raised before calling a model when a scope has exhausted its token budget."""

    status_code: int = 429

    def __init__(
        self,
        *,
        scope: str,
        limit: int,
        used: int,
        message: str | None = None,
    ) -> None:
        self.scope = scope
        self.limit = limit
        self.used = used
        super().__init__(
            message or f"Token budget exceeded for scope {scope!r}: used {used} of {limit} tokens."
        )


def _is_valid_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


class TokenBudget(AbstractCapability[Any]):
    """Per-scope atomic token budget guardrail backed by ``app.cache``.

    ``scope`` must be provided explicitly as a non-empty string or a zero-argument callable
    returning a non-empty string (fail-closed; never falls back to a default user scope).
    """

    def __init__(
        self,
        *,
        limit: int,
        window: timedelta = timedelta(days=1),
        scope: str | Callable[[], str],
        reserve: int = 0,
        cache_store: str | None = None,
        prefix: str = "karu:ai:budget",
    ) -> None:
        if not _is_valid_int(limit) or limit < 1:
            raise ValueError("TokenBudget limit must be an integer >= 1.")
        if not _is_valid_int(reserve) or reserve < 0:
            raise ValueError("TokenBudget reserve must be an integer >= 0.")
        if reserve > limit:
            raise ValueError(f"TokenBudget reserve ({reserve}) must not exceed limit ({limit}).")
        if not isinstance(window, timedelta) or window <= timedelta(0):
            raise ValueError("TokenBudget window must be a positive timedelta.")
        if not isinstance(prefix, str) or not prefix.strip():
            raise ValueError("TokenBudget prefix must be a non-empty string.")
        if isinstance(scope, str):
            if not scope.strip():
                raise AIError("TokenBudget scope must be a non-empty string.")
        elif not callable(scope):
            raise AIError("TokenBudget scope must be a non-empty string or callable.")

        self._limit = limit
        self._window = window
        self._scope = scope
        self._reserve = reserve
        self._cache_store = cache_store
        self._prefix = prefix.strip()

    def _resolve_scope(self) -> str:
        raw = self._scope() if callable(self._scope) else self._scope
        if not isinstance(raw, str) or not raw.strip():
            raise AIError("TokenBudget scope must resolve to a non-empty string.")
        return raw.strip()

    def _bucket_key(self, scope: str, now: datetime) -> str:
        window_seconds = self._window.total_seconds()
        bucket = int(now.timestamp() // window_seconds)
        return f"{self._prefix}:{scope}:{bucket}"

    async def _adjust_counter(self, repo: Any, key: str, delta: int, ttl_seconds: float) -> None:
        if delta > 0:
            await repo.add(key, 0, ttl=ttl_seconds)
            await repo.increment(key, delta)
        elif delta < 0:
            new_value = await repo.decrement(key, -delta)
            if new_value < 0:
                await repo.compare_and_swap(key, new_value, 0, ttl=ttl_seconds)

    async def wrap_run(self, ctx: RunContext[Any], *, handler: Any) -> AgentRunResult[Any]:
        """Enforce the per-scope budget before the run, reconcile usage, and emit an event."""
        import asyncio

        app = require_app("ai.TokenBudget()")
        resolved_scope = self._resolve_scope()
        ttl_seconds = self._window.total_seconds()
        key = self._bucket_key(resolved_scope, dates.now())
        repo = app.cache.use(self._cache_store)

        reserved = self._reserve
        if reserved > 0:
            await repo.add(key, 0, ttl=ttl_seconds)
            after = int(await repo.increment(key, reserved))
            if after > self._limit:
                await asyncio.shield(self._adjust_counter(repo, key, -reserved, ttl_seconds))
                raise TokenBudgetExceededError(
                    scope=resolved_scope,
                    limit=self._limit,
                    used=max(0, after - reserved),
                )
        else:
            raw_used = await repo.get(key, 0)
            used = int(raw_used) if raw_used is not None else 0
            if used >= self._limit:
                raise TokenBudgetExceededError(
                    scope=resolved_scope,
                    limit=self._limit,
                    used=used,
                )

        input_before = ctx.usage.input_tokens
        output_before = ctx.usage.output_tokens
        result: AgentRunResult[Any] | None = None
        try:
            result = await handler()
        finally:
            usage = result.usage if result is not None else ctx.usage
            delta_in = max(0, usage.input_tokens - input_before)
            delta_out = max(0, usage.output_tokens - output_before)
            delta_total = delta_in + delta_out
            net_delta = delta_total - reserved
            if net_delta != 0:
                await asyncio.shield(self._adjust_counter(repo, key, net_delta, ttl_seconds))

        agent_name = (ctx.agent.name if ctx.agent is not None else None) or "agent"
        response = getattr(result, "response", None)
        model_name = (
            getattr(response, "model_name", None)
            or getattr(ctx.model, "model_name", None)
            or "unknown"
        )
        await dispatch(
            AIUsageRecorded(
                agent=agent_name,
                model=str(model_name),
                scope=resolved_scope,
                input_tokens=delta_in,
                output_tokens=delta_out,
                total_tokens=delta_total,
                recorded_at=dates.now(),
            )
        )
        return result
