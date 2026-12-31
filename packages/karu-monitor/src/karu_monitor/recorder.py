"""Per-unit activity buffering, sampling, N+1 detection, and batch persistence."""

from __future__ import annotations

import secrets
from collections import Counter
from collections.abc import Generator, MutableMapping
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from karu import current_app, db, log, on_finish_for, services_of
from karu.auth import user as current_user
from karu.dates import now
from karu.log import scrub_value
from karu.strings import ulid

from karu_monitor.models import MonitorBase
from karu_monitor.privacy import extra_secret_keys, sanitize_text, scrub_content
from karu_monitor.settings import RuntimeSettings, read_runtime_settings

__all__ = [
    "BatchBuffer",
    "PendingEntry",
    "batch_for_request",
    "bind_request_batch",
    "current_batch",
    "current_user_id",
    "end_batch",
    "ensure_batch",
    "flush_batch",
    "is_recording_paused",
    "recording_paused",
    "start_batch",
]

_paused_var: ContextVar[bool] = ContextVar("karu_monitor_paused", default=False)
_batch_var: ContextVar[BatchBuffer | None] = ContextVar("karu_monitor_batch", default=None)
_REQUEST_BATCH_KEY = "_karu_monitor_batch"
_FLUSH_KEY = object()
_MAX_TAG_LENGTH = 255
_MAX_SUMMARY_LENGTH = 500


@dataclass(slots=True)
class PendingEntry:
    """An activity entry buffered in memory until the unit of work finishes."""

    type: str
    summary: str
    content: dict[str, Any]
    status: str | None = None
    duration_ms: float | None = None
    family_hash: str | None = None
    user_id: str | None = None
    tags: list[str] = field(default_factory=list)
    occurred_at: datetime = field(default_factory=now)
    is_error: bool = False
    is_slow: bool = False


@dataclass(slots=True)
class BatchBuffer:
    """All entries captured during a single HTTP request, job, command, or scope."""

    batch_id: str = field(default_factory=ulid)
    entries: list[PendingEntry] = field(default_factory=list)
    ignored: bool = False
    flushed: bool = False
    has_error: bool = False
    has_slow: bool = False
    user_id: str | None = None
    query_count: int = 0
    query_duration_ms: float = 0.0

    def add(self, entry: PendingEntry) -> None:
        if self.ignored or self.flushed:
            return
        self.entries.append(entry)
        if entry.is_error:
            self.has_error = True
        if entry.is_slow:
            self.has_slow = True


def current_user_id() -> str | None:
    """Return the signed-in user's identifier as a string, or ``None`` for guests."""
    try:
        signed_in = current_user()
    except Exception:
        return None
    if signed_in is None:
        return None
    get_id = getattr(signed_in, "auth_id", None)
    if callable(get_id):
        val = get_id()
        return None if val is None else str(val)
    raw_id = getattr(signed_in, "id", None)
    return None if raw_id is None else str(raw_id)


def is_recording_paused() -> bool:
    """Return True while monitor's own DB reads/writes are executing."""
    return _paused_var.get()


@contextmanager
def recording_paused() -> Generator[None]:
    """Suppress monitor watchers inside this context to prevent feedback loops."""
    token = _paused_var.set(True)
    try:
        yield
    finally:
        _paused_var.reset(token)


def current_batch() -> BatchBuffer | None:
    """Return the active ``BatchBuffer`` for the current unit of work, if any."""
    return _batch_var.get()


def bind_request_batch(request: Any, batch: BatchBuffer) -> None:  # noqa: ANN401
    """Attach ``batch`` to ``request.scope`` so error hooks share ``batch_id``."""
    scope = getattr(request, "scope", None)
    if isinstance(scope, MutableMapping):
        scope[_REQUEST_BATCH_KEY] = batch


def batch_for_request(request: Any) -> BatchBuffer | None:  # noqa: ANN401
    """Return the ``BatchBuffer`` attached to ``request``, even if ignored or flushed."""
    scope = getattr(request, "scope", None)
    if not isinstance(scope, MutableMapping):
        return None
    batch = scope.get(_REQUEST_BATCH_KEY)
    return batch if isinstance(batch, BatchBuffer) else None


def start_batch(*, ignored: bool = False) -> tuple[BatchBuffer, Any]:
    """Start a fresh ``BatchBuffer`` for the current unit of work and return ``(batch, token)``."""
    batch = BatchBuffer(ignored=ignored)
    token = _batch_var.set(batch)
    return batch, token


def end_batch(token: Any) -> None:  # noqa: ANN401 - ContextVar Token
    """Reset the active ``BatchBuffer`` context variable."""
    _batch_var.reset(token)


def ensure_batch() -> BatchBuffer | None:
    """Return the active batch, creating one with an ``on_finish`` flush if inside a UnitScope."""
    if _paused_var.get():
        return None
    batch = _batch_var.get()
    if batch is not None and not batch.flushed:
        return None if batch.ignored else batch
    if current_app() is None:
        return None
    batch = BatchBuffer()
    _batch_var.set(batch)
    with suppress(RuntimeError):
        on_finish_for(_FLUSH_KEY, lambda: flush_batch(batch))
    return batch


def _should_keep_batch(batch: BatchBuffer, cfg: RuntimeSettings) -> bool:
    if not cfg.recording:
        return False
    if cfg.record_errors and batch.has_error:
        return True
    if batch.has_slow:
        return True
    if cfg.sample_rate >= 1.0:
        return True
    if cfg.sample_rate <= 0.0:
        return False
    return (secrets.randbelow(10_000) / 10_000.0) < cfg.sample_rate


def _apply_thresholds_and_filter(batch: BatchBuffer, cfg: RuntimeSettings) -> list[PendingEntry]:
    """Filter disabled watchers, evaluate slow/N+1 flags, and backfill batch user_id."""
    query_hashes: Counter[str] = Counter(
        e.family_hash for e in batch.entries if e.type == "query" and e.family_hash
    )
    n_plus_one_hashes = {
        h for h, count in query_hashes.items() if count >= cfg.n_plus_one_threshold
    }

    _type_toggles = {
        "request": cfg.watch_requests,
        "query": cfg.watch_queries,
        "exception": cfg.watch_exceptions,
        "job": cfg.watch_jobs,
        "schedule": cfg.watch_schedule,
        "workflow": cfg.watch_workflows,
        "auth": cfg.watch_auth,
        "log": cfg.watch_logs,
        "model": cfg.watch_models,
        "http_client": cfg.watch_http_client,
        "mail": cfg.watch_mail,
        "cache": cfg.watch_cache,
        "command": cfg.watch_commands,
        "broadcast": cfg.watch_broadcasts,
    }

    kept: list[PendingEntry] = []
    for entry in batch.entries:
        if not _type_toggles.get(entry.type, True):
            continue

        if entry.user_id is None and batch.user_id is not None:
            entry.user_id = batch.user_id

        if entry.type == "request" and entry.duration_ms is not None:
            if entry.duration_ms >= cfg.slow_request_ms:
                entry.is_slow = True
                batch.has_slow = True
                if "slow" not in entry.tags:
                    entry.tags.append("slow")
        elif entry.type == "query":
            if entry.duration_ms is not None and entry.duration_ms >= cfg.slow_query_ms:
                entry.is_slow = True
                batch.has_slow = True
                if "slow" not in entry.tags:
                    entry.tags.append("slow")
            if entry.family_hash and entry.family_hash in n_plus_one_hashes:
                entry.is_slow = True
                batch.has_slow = True
                entry.content["n_plus_one"] = True
                entry.content["duplicate_count"] = query_hashes[entry.family_hash]
                if "n+1" not in entry.tags:
                    entry.tags.append("n+1")

        kept.append(entry)
    return kept


def _extra_tags_for(entry: PendingEntry) -> list[str]:
    from karu_monitor.watchers.base import MonitorBuilder

    try:
        ext = services_of(MonitorBuilder)
    except Exception:
        return []
    out: list[str] = []
    for provider in ext.tag_providers:
        with suppress(Exception):
            out.extend(provider(entry))
    return out


async def flush_batch(batch: BatchBuffer | None = None) -> int:
    """Persist buffered entries for ``batch`` in a single transaction.

    Never raises: storage errors are logged so monitoring never breaks user requests.
    """
    target = batch if batch is not None else _batch_var.get()
    if target is None or target.ignored or target.flushed or not target.entries:
        return 0
    target.flushed = True
    if current_app() is None:
        return 0

    with recording_paused():
        try:
            cfg = await read_runtime_settings()
            entries = _apply_thresholds_and_filter(target, cfg)
            if not entries:
                return 0
            want_aggregates = cfg.recording and cfg.aggregates_enabled
            keep_entries = _should_keep_batch(target, cfg)
            if not want_aggregates and not keep_entries:
                return 0

            entry_rows: list[dict[str, Any]] = []
            tag_rows: list[dict[str, Any]] = []
            if keep_entries:
                secret_keys = extra_secret_keys()
                for item in entries:
                    entry_id = ulid()
                    scrubbed = scrub_content(
                        item.content, max_bytes=cfg.max_payload_bytes, extra_keys=secret_keys
                    )
                    if not isinstance(scrubbed, dict):
                        scrubbed = {"value": scrubbed}
                    scrubbed_summary = str(scrub_value(item.summary, extra_secret_keys=secret_keys))
                    entry_rows.append(
                        {
                            "id": entry_id,
                            "batch_id": target.batch_id,
                            "family_hash": item.family_hash,
                            "type": item.type[:32],
                            "status": item.status[:32] if item.status else None,
                            "duration_ms": item.duration_ms,
                            "user_id": item.user_id[:255] if item.user_id else None,
                            "summary": sanitize_text(
                                scrubbed_summary, max_bytes=_MAX_SUMMARY_LENGTH
                            ),
                            "content": scrubbed,
                            "occurred_at": item.occurred_at,
                        }
                    )
                    seen_tags: set[str] = set()
                    all_tags = list(item.tags)
                    if item.user_id:
                        all_tags.append(f"user:{item.user_id}")
                    all_tags.extend(_extra_tags_for(item))
                    for raw_tag in all_tags:
                        scrubbed_tag = str(scrub_value(raw_tag, extra_secret_keys=secret_keys))
                        cleaned_tag = sanitize_text(scrubbed_tag.strip(), max_bytes=_MAX_TAG_LENGTH)
                        if cleaned_tag and cleaned_tag not in seen_tags:
                            seen_tags.add(cleaned_tag)
                            tag_rows.append({"entry_id": entry_id, "tag": cleaned_tag})

            import sqlalchemy as sa

            entries_table = MonitorBase.metadata.tables["monitor_entries"]
            tags_table = MonitorBase.metadata.tables["monitor_entry_tags"]

            async with db.session() as session:
                if want_aggregates:
                    from karu_monitor.aggregates import record_batch_aggregates

                    await record_batch_aggregates(entries, session=session)
                if entry_rows:
                    await session.execute(sa.insert(entries_table), entry_rows)
                if tag_rows:
                    await session.execute(sa.insert(tags_table), tag_rows)
            return len(entry_rows)
        except Exception as exc:
            log.warning("monitor.flush_failed", error=f"{type(exc).__name__}: {exc}")
            return 0
