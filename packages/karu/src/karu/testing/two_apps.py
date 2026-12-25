"""Boot two App instances sharing Redis/DB to test cross-node (multi-process) behaviour."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable, Iterator, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass

from karu.options import Options
from karu.testing.client import TestClient

__all__ = ["AppPair", "two_apps"]


@dataclass(frozen=True, slots=True)
class AppPair:
    """Two independently booted nodes (``a`` and ``b``) sharing external state."""

    a: TestClient
    b: TestClient

    def __iter__(self) -> Iterator[TestClient]:
        yield self.a
        yield self.b


@asynccontextmanager
async def two_apps(
    options: Options | Callable[[], Options] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    redis_url: str | None = None,
    db_url: str | None = None,
) -> AsyncGenerator[AppPair]:
    """Yield two ``TestClient`` nodes, each with its own ``App``, scopes, clock and pools.

    ``redis_url`` points both nodes at the same Redis (and selects ``CACHE_DRIVER=redis`` and
    ``BROADCAST_DRIVER=redis``);
    ``db_url`` shares one database (use a file SQLite or Postgres URL; ``:memory:`` is private
    per node). ``options`` may be an ``Options`` or a zero-arg factory (called once per node,
    use it when the options hold per-node state such as drivers). Extra ``env`` entries apply
    to both nodes. Both nodes' lifespans are entered and closed in order.

        async with two_apps(opts, redis_url=require_redis()) as (a, b):
            await a.app.cache.put("k", 1)
            assert await b.app.cache.get("k") == 1
    """
    merged: dict[str, str] = dict(env or {})
    if redis_url is not None:
        merged.setdefault("REDIS_URL", redis_url)
        merged.setdefault("CACHE_DRIVER", "redis")
        merged.setdefault("BROADCAST_DRIVER", "redis")
    if db_url is not None:
        merged.setdefault("DB_URL", db_url)

    def _options() -> Options:
        if options is None:
            return Options()
        return options if isinstance(options, Options) else options()

    async with AsyncExitStack() as stack:
        node_a = await stack.enter_async_context(TestClient(_options(), env=merged))
        node_b = await stack.enter_async_context(TestClient(_options(), env=merged))
        yield AppPair(node_a, node_b)
