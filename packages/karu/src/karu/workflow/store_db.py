"""SQLite/PostgreSQL DatabaseWorkflowStore and migrations (lazy karu.db imports)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from karu import date as karu_date
from karu._internal.json import decode_json, encode_json_str
from karu._internal.protocols import Clock
from karu._internal.strings import validate_sql_identifier
from karu.workflow.types import (
    _UNSET,
    TERMINAL_STATUSES,
    WorkflowError,
    WorkflowEvent,
    WorkflowNotFoundError,
    WorkflowRun,
    WorkflowStatus,
    resolve_now,
)

__all__ = [
    "DatabaseWorkflowStore",
    "create_workflow_tables",
    "workflows_migration",
]


def _parse_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return karu_date.parse(str(value))


def _row_to_run(row: Mapping[str, Any]) -> WorkflowRun:
    raw_result = row.get("result_json")
    created_at = _parse_dt(row["created_at"]) or karu_date.now()
    updated_at = _parse_dt(row["updated_at"]) or created_at
    return WorkflowRun(
        id=str(row["id"]),
        name=str(row["name"]),
        status=row["status"],
        payload=decode_json(str(row["payload_json"])),
        result=None if raw_result is None else decode_json(str(raw_result)),
        error=None if row.get("error") is None else str(row["error"]),
        wake_at=_parse_dt(row.get("wake_at")),
        waiting_signal=(None if row.get("waiting_signal") is None else str(row["waiting_signal"])),
        parent_run_id=None if row.get("parent_run_id") is None else str(row["parent_run_id"]),
        created_at=created_at,
        updated_at=updated_at,
        completed_at=_parse_dt(row.get("completed_at")),
        queue=None if row.get("queue") is None else str(row["queue"]),
    )


def _row_to_event(row: Mapping[str, Any]) -> WorkflowEvent:
    return WorkflowEvent(
        seq=int(row["seq"]),
        run_id=str(row["run_id"]),
        kind=str(row["kind"]),
        key=str(row["event_key"]),
        payload_json=str(row["payload_json"]),
        created_at=_parse_dt(row["created_at"]) or karu_date.now(),
    )


async def create_workflow_tables(
    schema: Any,
    *,
    runs_table: str = "workflow_runs",
    history_table: str = "workflow_history",
    signals_table: str = "workflow_signals",
) -> None:
    """Create ``workflow_runs``, ``workflow_history``, and ``workflow_signals`` tables."""
    from karu.db.dialect import validate_identifier

    runs = validate_identifier(runs_table)
    history = validate_identifier(history_table)
    signals = validate_identifier(signals_table)

    if not await schema.has_table(runs):

        def _runs_bp(bp: Any) -> None:
            bp.string("id", 64).primary()
            bp.string("name", 255)
            bp.string("status", 32)
            bp.text("payload_json")
            bp.text("result_json").nullable()
            bp.text("error").nullable()
            bp.timestamp_tz("wake_at").nullable()
            bp.string("waiting_signal", 255).nullable()
            bp.string("parent_run_id", 64).nullable()
            bp.string("queue", 191).nullable()
            bp.timestamp_tz("created_at")
            bp.timestamp_tz("updated_at")
            bp.timestamp_tz("completed_at").nullable()
            bp.index(("status", "updated_at"), name=f"{runs}_status_idx")
            bp.index(("parent_run_id",), name=f"{runs}_parent_idx")

        await schema.create(runs, _runs_bp)

    if not await schema.has_table(history):

        def _history_bp(bp: Any) -> None:
            bp.id("seq")
            bp.string("run_id", 64)
            bp.string("kind", 32)
            bp.string("event_key", 255)
            bp.text("payload_json")
            bp.timestamp_tz("created_at")
            bp.unique(("run_id", "kind", "event_key"), name=f"{history}_run_kind_key_uq")

        await schema.create(history, _history_bp)

    if not await schema.has_table(signals):

        def _signals_bp(bp: Any) -> None:
            bp.id()
            bp.string("run_id", 64)
            bp.string("name", 255)
            bp.text("payload_json")
            bp.timestamp_tz("consumed_at").nullable()
            bp.timestamp_tz("created_at")
            bp.index(("run_id", "name", "consumed_at"), name=f"{signals}_pending_idx")

        await schema.create(signals, _signals_bp)


def workflows_migration(
    *,
    name: str = "0000_create_workflow_tables",
    runs_table: str = "workflow_runs",
    history_table: str = "workflow_history",
    signals_table: str = "workflow_signals",
) -> Any:
    """Return a forward-only ``Migration`` creating durable workflow tables."""
    from karu.db.dialect import validate_identifier
    from karu.migrate import Migration

    runs = validate_identifier(runs_table)
    history = validate_identifier(history_table)
    signals = validate_identifier(signals_table)

    async def _up(schema: Any) -> None:
        await create_workflow_tables(
            schema,
            runs_table=runs,
            history_table=history,
            signals_table=signals,
        )

    return Migration(name=name, up=_up)


class DatabaseWorkflowStore:
    """SQLite/PostgreSQL durable workflow store with atomic claims and idempotent history.

    Accepts either a ``DB`` instance or a Karu ``App`` (resolving ``app.db`` on demand) and
    lazily imports ``karu.db`` inside methods so base ``import karu`` never loads SQLAlchemy.
    """

    def __init__(
        self,
        db: Any,
        *,
        runs_table: str = "workflow_runs",
        history_table: str = "workflow_history",
        signals_table: str = "workflow_signals",
        clock: Clock | None = None,
    ) -> None:
        for tbl in (runs_table, history_table, signals_table):
            validate_sql_identifier(tbl, label="workflow table identifier")
        self._db_or_app = db
        self._runs_table = runs_table
        self._history_table = history_table
        self._signals_table = signals_table
        self._clock = clock

    def _resolve_db(self) -> Any:
        return getattr(self._db_or_app, "db", self._db_or_app)

    def _now(self, override: datetime | None = None) -> datetime:
        return resolve_now(self._clock, override)

    def _db_dt(self, value: datetime | None) -> Any:
        if value is None:
            return None
        if self._resolve_db().dialect.name == "sqlite":
            dt = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
            return dt.astimezone(UTC).isoformat()
        return value

    async def create_run(
        self,
        *,
        run_id: str,
        name: str,
        payload: Mapping[str, Any],
        parent_run_id: str | None = None,
        queue: str | None = None,
        now: datetime | None = None,
    ) -> WorkflowRun:
        ts = self._now(now)
        payload_json = encode_json_str(dict(payload))
        cleaned_queue = queue.strip() if isinstance(queue, str) and queue.strip() else None
        record = {
            "id": run_id,
            "name": name,
            "status": "pending",
            "payload_json": payload_json,
            "result_json": None,
            "error": None,
            "wake_at": None,
            "waiting_signal": None,
            "parent_run_id": parent_run_id,
            "queue": cleaned_queue,
            "created_at": ts,
            "updated_at": ts,
            "completed_at": None,
        }
        from karu.db.errors import UniqueViolationError

        try:
            await self._resolve_db().table(self._runs_table).insert(record)
        except UniqueViolationError as exc:
            raise WorkflowError(f"Workflow run {run_id!r} already exists.") from exc
        return _row_to_run(record)

    async def get_run(self, run_id: str) -> WorkflowRun | None:
        row: dict[str, Any] | None = await (
            self._resolve_db().table(self._runs_table).where("id", run_id).use_writer().first()
        )
        return None if row is None else _row_to_run(row)

    async def list_runs(
        self,
        *,
        workflow_name: str | None = None,
        status: WorkflowStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[WorkflowRun]:
        cap = max(0, int(limit))
        skip = max(0, int(offset))
        if cap == 0:
            return []
        query = self._resolve_db().table(self._runs_table).use_writer()
        if workflow_name is not None:
            query = query.where("name", workflow_name)
        if status is not None:
            query = query.where("status", status)
        query = query.order_by("created_at", "desc").order_by("id", "desc").limit(cap)
        if skip > 0:
            query = query.offset(skip)
        rows: list[dict[str, Any]] = await query.get()
        return [_row_to_run(r) for r in rows]

    async def claim_run(
        self,
        run_id: str,
        *,
        expected_statuses: Sequence[WorkflowStatus] = ("pending", "waiting"),
        now: datetime | None = None,
    ) -> WorkflowRun | None:
        return await self._apply_status_update(
            run_id,
            "running",
            expected_statuses=expected_statuses,
            wake_at=None,
            waiting_signal=None,
            now=now,
        )

    async def record_event(
        self,
        run_id: str,
        kind: str,
        key: str,
        payload: Any,
        *,
        now: datetime | None = None,
    ) -> WorkflowEvent:
        existing_run = await self.get_run(run_id)
        if existing_run is None:
            raise WorkflowNotFoundError(f"Workflow run {run_id!r} not found.")
        ts = self._now(now)
        encoded = encode_json_str(payload)
        sql = (
            f"INSERT INTO {self._history_table} "  # noqa: S608
            "(run_id, kind, event_key, payload_json, created_at) "
            "VALUES (:run_id, :kind, :event_key, :payload_json, :created_at) "
            "ON CONFLICT (run_id, kind, event_key) DO NOTHING"
        )
        await self._resolve_db().exec(
            sql,
            {
                "run_id": run_id,
                "kind": kind,
                "event_key": key,
                "payload_json": encoded,
                "created_at": self._db_dt(ts),
            },
        )
        row: dict[str, Any] | None = await (
            self._resolve_db()
            .table(self._history_table)
            .where("run_id", run_id)
            .where("kind", kind)
            .where("event_key", key)
            .use_writer()
            .first()
        )
        if row is None:
            raise WorkflowNotFoundError(
                f"Failed to read recorded event ({kind}, {key}) for {run_id!r}."
            )
        return _row_to_event(row)

    async def list_events(self, run_id: str) -> list[WorkflowEvent]:
        rows: list[dict[str, Any]] = await (
            self._resolve_db()
            .table(self._history_table)
            .where("run_id", run_id)
            .order_by("seq", "asc")
            .use_writer()
            .get()
        )
        return [_row_to_event(r) for r in rows]

    async def record_signal(
        self,
        run_id: str,
        name: str,
        payload: Any = None,
        *,
        now: datetime | None = None,
    ) -> None:
        existing_run = await self.get_run(run_id)
        if existing_run is None:
            raise WorkflowNotFoundError(f"Workflow run {run_id!r} not found.")
        ts = self._now(now)
        await (
            self._resolve_db()
            .table(self._signals_table)
            .insert(
                {
                    "run_id": run_id,
                    "name": name,
                    "payload_json": encode_json_str(payload),
                    "consumed_at": None,
                    "created_at": ts,
                }
            )
        )

    async def consume_signal(self, run_id: str, name: str) -> tuple[bool, Any]:
        ts = self._now()
        tbl = self._signals_table
        sql = (
            f"UPDATE {tbl} SET consumed_at = :now "  # noqa: S608
            f"WHERE id = ("
            f"SELECT id FROM {tbl} WHERE run_id = :run_id AND name = :name "
            f"AND consumed_at IS NULL ORDER BY id ASC LIMIT 1"
            f") AND consumed_at IS NULL RETURNING payload_json"
        )
        res = await self._resolve_db().exec(
            sql, {"now": self._db_dt(ts), "run_id": run_id, "name": name}
        )
        if not res.rows:
            return False, None
        return True, decode_json(str(res.rows[0]["payload_json"]))

    async def drain_signals(self, run_id: str, name: str) -> list[Any]:
        ts = self._now()
        tbl = self._signals_table
        sql = (
            f"UPDATE {tbl} SET consumed_at = :now "  # noqa: S608
            f"WHERE run_id = :run_id AND name = :name AND consumed_at IS NULL "
            f"RETURNING id, payload_json"
        )
        res = await self._resolve_db().exec(
            sql, {"now": self._db_dt(ts), "run_id": run_id, "name": name}
        )
        if not res.rows:
            return []
        ordered = sorted(res.rows, key=lambda r: int(r["id"]))
        return [decode_json(str(row["payload_json"])) for row in ordered]

    async def has_pending_signal(self, run_id: str, name: str) -> bool:
        row: dict[str, Any] | None = await (
            self._resolve_db()
            .table(self._signals_table)
            .where("run_id", run_id)
            .where("name", name)
            .where_null("consumed_at")
            .use_writer()
            .first()
        )
        return row is not None

    async def _apply_status_update(
        self,
        run_id: str,
        status: WorkflowStatus,
        *,
        expected_statuses: Sequence[WorkflowStatus] | None,
        result: Any = _UNSET,
        error: str | None = _UNSET,
        wake_at: datetime | None = _UNSET,
        waiting_signal: str | None = _UNSET,
        completed_at: datetime | None = _UNSET,
        now: datetime | None = None,
    ) -> WorkflowRun | None:
        ts = self._now(now)
        sets = ["status = :status", "updated_at = :updated_at"]
        params: dict[str, Any] = {"id": run_id, "status": status, "updated_at": self._db_dt(ts)}
        if result is not _UNSET:
            sets.append("result_json = :result_json")
            params["result_json"] = encode_json_str(result)
        if error is not _UNSET:
            sets.append("error = :error")
            params["error"] = error
        if wake_at is not _UNSET:
            sets.append("wake_at = :wake_at")
            params["wake_at"] = self._db_dt(wake_at)
        if waiting_signal is not _UNSET:
            sets.append("waiting_signal = :waiting_signal")
            params["waiting_signal"] = waiting_signal
        if completed_at is not _UNSET:
            sets.append("completed_at = :completed_at")
            params["completed_at"] = self._db_dt(completed_at)
        elif status in TERMINAL_STATUSES:
            sets.append("completed_at = :completed_at")
            params["completed_at"] = self._db_dt(ts)

        where_sql = "id = :id"
        if expected_statuses is not None:
            statuses = tuple(expected_statuses)
            if not statuses:
                return None
            placeholders: list[str] = []
            for idx, st in enumerate(statuses):
                key = f"exp_st_{idx}"
                placeholders.append(f":{key}")
                params[key] = st
            where_sql = f"id = :id AND status IN ({', '.join(placeholders)})"

        sql = f"UPDATE {self._runs_table} SET {', '.join(sets)} WHERE {where_sql} RETURNING *"  # noqa: S608
        res = await self._resolve_db().exec(sql, params)
        if not res.rows:
            return None
        return _row_to_run(res.rows[0])

    async def transition_status(
        self,
        run_id: str,
        status: WorkflowStatus,
        *,
        expected_statuses: Sequence[WorkflowStatus],
        result: Any = _UNSET,
        error: str | None = _UNSET,
        wake_at: datetime | None = _UNSET,
        waiting_signal: str | None = _UNSET,
        completed_at: datetime | None = _UNSET,
        now: datetime | None = None,
    ) -> WorkflowRun | None:
        return await self._apply_status_update(
            run_id,
            status,
            expected_statuses=expected_statuses,
            result=result,
            error=error,
            wake_at=wake_at,
            waiting_signal=waiting_signal,
            completed_at=completed_at,
            now=now,
        )

    async def update_status(
        self,
        run_id: str,
        status: WorkflowStatus,
        *,
        result: Any = _UNSET,
        error: str | None = _UNSET,
        wake_at: datetime | None = _UNSET,
        waiting_signal: str | None = _UNSET,
        completed_at: datetime | None = _UNSET,
        now: datetime | None = None,
    ) -> WorkflowRun:
        updated = await self._apply_status_update(
            run_id,
            status,
            expected_statuses=None,
            result=result,
            error=error,
            wake_at=wake_at,
            waiting_signal=waiting_signal,
            completed_at=completed_at,
            now=now,
        )
        if updated is None:
            raise WorkflowNotFoundError(f"Workflow run {run_id!r} not found.")
        return updated
