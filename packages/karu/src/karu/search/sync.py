"""Automatic model lifecycle synchronization into karu.search (direct or queued)."""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any, Literal

from karu._internal.scope import after_commit, require_app
from karu.event.dispatcher import ListenerRegistration
from karu.search.manager import is_syncing_disabled
from karu.search.types import Searchable, extract_document, resolve_index_name

__all__ = ["SearchSyncJob", "wire_searchable_models"]


@dataclass(slots=True)
class SearchSyncJob:
    """Allowlisted JSON-only queue job synchronizing a model document into ``app.search``."""

    __karu_job_name__ = "karu.search.sync"
    queue = "default"
    after_commit = True

    action: Literal["index", "remove"]
    index_name: str
    doc_id: str
    document: dict[str, Any] | None = None

    def to_payload(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "index_name": self.index_name,
            "doc_id": self.doc_id,
            "document": dict(self.document) if self.document is not None else None,
        }

    async def handle(self) -> None:
        app = require_app("karu.search.sync")
        if self.action == "index":
            if self.document is not None:
                await app.search.engine.upsert(self.index_name, [self.document])
        elif self.action == "remove":
            await app.search.engine.delete(self.index_name, [self.doc_id])
        else:
            raise ValueError(f"Unsupported SearchSyncJob action: {self.action!r}.")


def _is_registered_searchable(app: Any, instance: Any) -> bool:
    if not isinstance(instance, Searchable):
        return False
    models = getattr(app, "_searchable_models", ())
    return any(isinstance(instance, cls) for cls in models)


def wire_searchable_models(app: Any) -> None:
    """Bind model Created/Updated/Deleted/Restored events to ``app.search``."""
    try:
        from karu.model.events import Created, Deleted, Restored, Updated
    except ImportError:
        return

    async def _run_after_commit(fn: Any) -> None:
        res = after_commit(fn)
        if inspect.isawaitable(res):
            await res

    async def _on_upsert(event: Any) -> None:
        if is_syncing_disabled():
            return
        model_obj = event.model
        if not _is_registered_searchable(app, model_obj):
            return
        index_name = resolve_index_name(model_obj)
        doc_id, doc = extract_document(model_obj)
        target_queue = str(app.config.search.queue).strip()
        if target_queue:
            await app.queue.dispatch(
                SearchSyncJob(
                    action="index",
                    index_name=index_name,
                    doc_id=doc_id,
                    document=doc,
                ),
                queue=target_queue,
            )
            return
        await _run_after_commit(lambda: app.search.engine.upsert(index_name, [doc]))

    async def _on_delete(event: Any) -> None:
        if is_syncing_disabled():
            return
        model_obj = event.model
        if not _is_registered_searchable(app, model_obj):
            return
        index_name = resolve_index_name(model_obj)
        doc_id = str(model_obj.search_key()).strip()
        if not doc_id:
            return
        target_queue = str(app.config.search.queue).strip()
        if target_queue:
            await app.queue.dispatch(
                SearchSyncJob(
                    action="remove",
                    index_name=index_name,
                    doc_id=doc_id,
                ),
                queue=target_queue,
            )
            return
        await _run_after_commit(lambda: app.search.engine.delete(index_name, [doc_id]))

    # Register with after_commit=False so is_syncing_disabled() and the document snapshot are
    # evaluated synchronously (while still inside without_syncing_to_search() and before mutation);
    # actual engine writes defer to commit via _run_after_commit (or SearchSyncJob.after_commit).
    app.events.add(
        ListenerRegistration(Created, _on_upsert, after_commit=False, name="karu.search.created")
    )
    app.events.add(
        ListenerRegistration(Updated, _on_upsert, after_commit=False, name="karu.search.updated")
    )
    app.events.add(
        ListenerRegistration(Deleted, _on_delete, after_commit=False, name="karu.search.deleted")
    )
    app.events.add(
        ListenerRegistration(Restored, _on_upsert, after_commit=False, name="karu.search.restored")
    )
