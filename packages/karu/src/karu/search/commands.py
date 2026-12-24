"""Built-in console commands for karu.search (search:import, search:flush, search:status)."""

from __future__ import annotations

import inspect
from collections.abc import AsyncIterable, AsyncIterator, Callable, Mapping
from typing import Any

from karu._internal.scope import get_attr_without_masking
from karu.console._args import flag_value, positional_args
from karu.console.command import ConsoleContext
from karu.search._models import is_model, model_batches
from karu.search.types import Searchable, SearchError, without_private_fields

__all__ = [
    "SearchFlushCommand",
    "SearchImportCommand",
    "SearchStatusCommand",
]


def _loader(model_cls: type[Any]) -> Callable[[], Any] | None:
    """Return the class's own way to load the records to import, if it has one."""
    for name in ("all_searchable", "all"):
        loader = getattr(model_cls, name, None)
        if callable(loader):
            return loader
    return None


def _is_importable(model_cls: type[Any]) -> bool:
    """Return True if records can be loaded as objects that build their own search document."""
    if _loader(model_cls) is not None:
        return True
    return issubclass(model_cls, Searchable) and (
        is_model(model_cls) or callable(getattr(model_cls, "from_row", None))
    )


def _check_loaded(model_cls: type[Any], record: Any) -> Any:
    """Accept a loader's ``Searchable`` or mapping, dropping private columns from the latter."""
    if isinstance(record, Searchable):
        return record
    if isinstance(record, Mapping):
        return without_private_fields(model_cls, record)
    raise SearchError(
        f"The search loader of {model_cls.__qualname__} must return Searchable objects or "
        f"mappings, got {type(record).__qualname__}."
    )


async def _records(
    app: Any, model_cls: type[Any], index_name: str, batch_size: int
) -> AsyncIterator[Any]:
    """Yield the records to import, reading a model's table ``batch_size`` rows at a time.

    Rows are always hydrated: indexing them raw would bypass ``to_searchable_array()`` and put
    every column, hidden ones included, in the index.
    """
    loader = _loader(model_cls)
    if loader is not None:
        loaded = loader()
        if inspect.isawaitable(loaded):
            loaded = await loaded
        if isinstance(loaded, AsyncIterable):
            async for record in loaded:
                yield _check_loaded(model_cls, record)
        else:
            for record in loaded:
                yield _check_loaded(model_cls, record)
    elif is_model(model_cls):
        async for batch in model_batches(app, model_cls, batch_size):
            for record in batch:
                yield record
    else:
        table = getattr(model_cls, "__table__", None) or index_name
        for row in await app.db.table(table).get():
            yield model_cls.from_row(row)


async def _batches(records: AsyncIterator[Any], size: int) -> AsyncIterator[list[Any]]:
    batch: list[Any] = []
    async for record in records:
        batch.append(record)
        if len(batch) == size:
            yield batch
            batch = []
    if batch:
        yield batch


def _get_manager(c: ConsoleContext) -> Any:
    manager = get_attr_without_masking(c.app, "search") if c.app is not None else None
    if manager is None:
        c.error("Search manager is not configured on this app.")
    return manager


class SearchImportCommand:
    """Import registered searchable models into the active search engine in batches."""

    name = "search:import"
    description = "Import registered searchable models into the configured search engine."
    usage = "search:import [index] [--chunk=<size>]"

    async def handle(self, c: ConsoleContext) -> int:
        search_mgr = _get_manager(c)
        if search_mgr is None:
            return 1
        chunk_raw = flag_value(c.args, "--chunk")
        chunk_size = 500
        if chunk_raw is not None:
            try:
                chunk_size = int(chunk_raw)
                if chunk_size < 1:
                    raise ValueError
            except ValueError:
                c.error(f"Invalid --chunk size: {chunk_raw!r}.")
                return 1

        registered = search_mgr.registered_indexes()
        pos = positional_args(c.args)
        if pos:
            target = pos[0]
            if target not in registered:
                c.error(f"No searchable model registered for index {target!r}.")
                return 1
            targets = {target: registered[target]}
        else:
            targets = registered

        if not targets:
            c.info("No searchable models registered.")
            return 0

        unimportable = sorted(
            cls.__qualname__ for cls in targets.values() if not _is_importable(cls)
        )
        if unimportable:
            c.error(
                f"Cannot import {', '.join(unimportable)}: define searchable_as(), search_key() "
                "and to_searchable_array() on a karu.model class (or a class with from_row()), or "
                "provide an all_searchable() loader returning mappings."
            )
            return 1

        total_imported = 0
        for idx_name, model_cls in targets.items():
            count = 0
            try:
                records = _records(c.app, model_cls, idx_name, chunk_size)
                async for batch in _batches(records, chunk_size):
                    count += await search_mgr.index(batch, index=idx_name)
            except SearchError as exc:
                c.error(str(exc))
                return 1
            total_imported += count
            c.info(f"Imported {count} record(s) into index {idx_name!r}.")
        c.info(f"Search import complete ({total_imported} total record(s)).")
        return 0


class SearchFlushCommand:
    """Flush one or all registered search indexes."""

    name = "search:flush"
    description = "Flush all documents from one or all registered search indexes."
    usage = "search:flush [index]"

    async def handle(self, c: ConsoleContext) -> int:
        search_mgr = _get_manager(c)
        if search_mgr is None:
            return 1
        pos = positional_args(c.args)
        if pos:
            target = pos[0]
            await search_mgr.flush(target)
            c.info(f"Flushed search index {target!r}.")
            return 0
        registered = search_mgr.registered_indexes()
        if not registered:
            c.info("No searchable models registered.")
            return 0
        for idx_name in registered:
            await search_mgr.flush(idx_name)
            c.info(f"Flushed search index {idx_name!r}.")
        return 0


class SearchStatusCommand:
    """Report active search engine status and registered searchable models."""

    name = "search:status"
    description = "Display active search engine status and registered searchable models."
    usage = "search:status"

    async def handle(self, c: ConsoleContext) -> int:
        search_mgr = _get_manager(c)
        if search_mgr is None:
            return 1
        info = await search_mgr.status()
        engine_name = str(info.get("engine", type(search_mgr.engine).__name__))
        healthy = "healthy" if info.get("healthy", True) else "unhealthy"
        c.info(f"Search engine: {engine_name} ({healthy})")
        if info.get("error"):
            c.error(str(info["error"]))
        registered = search_mgr.registered_indexes()
        if registered:
            rows = [(idx, cls.__qualname__) for idx, cls in sorted(registered.items())]
            c.table(("Index", "Model"), rows, title="Registered Searchable Models")
        else:
            c.echo("No searchable models registered.")
        return 0
