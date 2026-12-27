"""Runtime settings stores (pure-stdlib MemorySettingsStore and lazy-DB DatabaseSettingsStore)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from karu import dates as karu_date
from karu._internal.json import copy_value, decode_json, encode_json_str
from karu._internal.protocols import Clock
from karu._internal.strings import validate_sql_identifier

__all__ = [
    "DatabaseSettingsStore",
    "MemorySettingsStore",
    "create_settings_table",
    "settings_migration",
]


class MemorySettingsStore:
    """In-memory runtime settings store with zero optional dependencies."""

    __slots__ = ("_data",)

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    def peek(self, key: str) -> tuple[bool, Any]:
        """Synchronously inspect a stored setting override."""
        if key not in self._data:
            return False, None
        return True, copy_value(self._data[key])

    def set_sync(self, key: str, value: Any) -> None:
        """Synchronously write a setting override."""
        self._data[key] = copy_value(value)

    def delete_sync(self, key: str) -> None:
        """Synchronously delete a setting override."""
        self._data.pop(key, None)

    async def get(self, key: str) -> tuple[bool, Any]:
        return self.peek(key)

    async def get_all(self) -> dict[str, Any]:
        return {key: copy_value(value) for key, value in self._data.items()}

    async def set(self, key: str, value: Any) -> None:
        self.set_sync(key, value)

    async def delete(self, key: str) -> None:
        self.delete_sync(key)


async def create_settings_table(schema: Any, *, table: str = "settings") -> None:
    """Create the ``settings`` table with a unique ``key`` column."""
    from karu.db.dialect import validate_identifier

    tbl = validate_identifier(table)
    if await schema.has_table(tbl):
        return

    def _settings_bp(bp: Any) -> None:
        bp.id()
        bp.string("key", 255)
        bp.text("value_json")
        bp.timestamps_tz()
        bp.unique("key")

    await schema.create(tbl, _settings_bp)


def settings_migration(
    *,
    name: str = "0000_create_settings_table",
    table: str = "settings",
) -> Any:
    """Return a forward-only ``Migration`` that creates the ``settings`` table."""
    from karu.db.dialect import validate_identifier
    from karu.migrate import Migration

    tbl = validate_identifier(table)

    async def _up(schema: Any) -> None:
        await create_settings_table(schema, table=tbl)

    return Migration(name=name, up=_up)


class DatabaseSettingsStore:
    """SQLite/PostgreSQL runtime settings store backed by a ``settings`` table.

    Accepts either a ``DB`` instance or a Karu ``App`` (resolving ``app.db`` on demand) and
    lazily imports ``karu.db`` inside async methods so base imports never load SQLAlchemy.
    """

    def __init__(
        self,
        db: Any,
        *,
        table: str = "settings",
        clock: Clock | None = None,
    ) -> None:
        self._db_or_app = db
        self._table = validate_sql_identifier(table)
        self._clock = clock

    def _resolve_db(self) -> Any:
        return getattr(self._db_or_app, "db", self._db_or_app)

    def _now(self) -> datetime:
        if self._clock is not None:
            return self._clock.now()
        return karu_date.now()

    async def _hint[T](self, op: Any) -> T:
        from karu.db.errors import missing_table_hint

        hint = (
            f"Settings table missing ({self._table}); "
            "add `settings_migration()` to Options.migrations or call "
            "`await create_settings_table(schema)` in a migration."
        )
        with missing_table_hint([self._table], hint):
            result: T = await op
            return result

    async def get(self, key: str) -> tuple[bool, Any]:
        row: dict[str, Any] | None = await self._hint(
            self._resolve_db()
            .table(self._table)
            .select("value_json")
            .where("key", key)
            .use_writer()
            .first()
        )
        if row is None:
            return False, None
        return True, decode_json(str(row["value_json"]))

    async def get_all(self) -> dict[str, Any]:
        rows: list[dict[str, Any]] = await self._hint(
            self._resolve_db().table(self._table).select("key", "value_json").use_writer().get()
        )
        return {str(row["key"]): decode_json(str(row["value_json"])) for row in rows}

    async def set(self, key: str, value: Any) -> None:
        now = self._now()
        record = {
            "key": key,
            "value_json": encode_json_str(value),
            "created_at": now,
            "updated_at": now,
        }
        await self._hint(
            self._resolve_db()
            .table(self._table)
            .upsert([record], ["key"], ["value_json", "updated_at"])
        )

    async def delete(self, key: str) -> None:
        await self._hint(self._resolve_db().table(self._table).where("key", key).delete())
