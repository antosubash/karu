"""Automatic model lifecycle synchronization into karu.search (direct or queued)."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from typing import Any

from karu._internal.models import is_mapped
from karu._internal.scope import after_commit, require_app
from karu.event.dispatcher import ListenerRegistration
from karu.search._models import (
    database_of,
    find_record,
    record_key,
    registered_classes,
)
from karu.search.manager import is_syncing_disabled
from karu.search.types import (
    Searchable,
    SearchError,
    extract_document,
    resolve_index_name,
    to_json_document,
)

__all__ = ["SearchSyncJob", "wire_searchable_models"]

# Stops a job whose document differs on every read, such as one that holds the current time.
_MAX_WRITES = 3


@dataclass(slots=True)
class SearchSyncJob:
    """Queue job that makes ``app.search`` match one record's current row.

    It carries keys instead of a document, so jobs that run late or twice still leave the index as
    the database is. After writing it reads the row again, because another worker may have indexed
    a newer version in between.
    """

    __karu_job_name__ = "karu.search.sync"
    after_commit = True

    index_name: str
    doc_id: str
    record_key: Any

    async def handle(self) -> None:
        app = require_app("karu.search.sync")
        await self.run(app, app.db)

    async def run(self, app: Any, db: Any) -> None:
        """Do the work with the record in ``db``."""
        model_cls = app.search.registered_indexes().get(self.index_name)
        if model_cls is None:
            raise SearchError(f"No searchable model registered for index {self.index_name!r}.")
        engine = app.search.engine
        written: dict[str, Any] | None = None
        for attempt in range(_MAX_WRITES):
            record = await find_record(app, db, model_cls, self.record_key)
            document = None if record is None else extract_document(record, model_cls=model_cls)
            current = None if document is None else to_json_document(document)
            if attempt and current == written:
                return
            if document is None:
                await engine.delete(self.index_name, [self.doc_id])
            else:
                await engine.upsert(self.index_name, [document])
            written = current


def wire_searchable_models(app: Any) -> None:
    """Bind model Created/Updated/Deleted/Restored events to ``app.search``.

    The row is already saved when these events fire, so a sync that fails is reported instead of
    failing the write or the callbacks that other code registered for after the commit.
    """
    try:
        from karu.orm.events import Created, Deleted, Restored, Updated
    except ImportError:
        return

    async def _reported(record: Any, step: Callable[[], Awaitable[Any]]) -> None:
        try:
            await step()
        except Exception as exc:
            await app.error_reporter.report(
                exc, phase="search.sync", model=type(record).__qualname__
            )

    async def _sync(record: Any, model_cls: type[Any], *, deleted: bool) -> None:
        index_name = resolve_index_name(model_cls)
        doc_id = str(model_cls.search_key(record)).strip()
        queue = app.config.search.queue.strip()
        # Jobs reread records from the default database, so those of another one are written
        # without the queue.
        db = database_of(app, record)
        job = SearchSyncJob(index_name, doc_id, record_key(record))
        if queue and db is app.db:
            write = partial(app.queue.dispatch, job, queue=queue)
        elif is_mapped(model_cls) or (db is app.db and type(record) is not model_cls):
            # Reads the row as the registered class, like search:import, and with the relations
            # that a SQLAlchemy model always loads.
            write = partial(job.run, app, db)
        elif deleted:
            write = partial(app.search.engine.delete, index_name, [doc_id])
        else:  # built now, before anything else changes the record
            document = extract_document(record, model_cls=model_cls)
            write = partial(app.search.engine.upsert, index_name, [document])
        pending = after_commit(lambda: _reported(record, write))
        if inspect.isawaitable(pending):
            await pending

    async def _on_event(event: Any) -> None:
        record = event.model
        if is_syncing_disabled() or not isinstance(record, Searchable):
            return
        deleted = isinstance(event, Deleted)
        for model_cls in registered_classes(app, record):
            await _reported(record, partial(_sync, record, model_cls, deleted=deleted))

    # after_commit=False runs the listeners at once, while without_syncing_to_search() still
    # applies. The engine write itself waits for the commit.
    for event_type in (Created, Updated, Restored, Deleted):
        app.events.add(
            ListenerRegistration(
                event_type,
                _on_event,
                after_commit=False,
                name=f"karu.search.{event_type.__name__.lower()}",
            )
        )
