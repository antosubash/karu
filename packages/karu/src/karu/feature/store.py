"""Feature flag stores (pure-stdlib MemoryFeatureStore and lazy-DB DatabaseFeatureStore)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from karu import dates as karu_date
from karu._internal.json import copy_value, decode_json, encode_json_str
from karu._internal.protocols import Clock
from karu._internal.strings import bounded_key, validate_sql_identifier
from karu.feature.types import normalize_feature_names

__all__ = [
    "DatabaseFeatureStore",
    "MemoryFeatureStore",
    "create_features_table",
    "features_migration",
]


def _normalize_purge_names(names: Sequence[str] | None) -> list[str] | None:
    if names is None:
        return None
    return normalize_feature_names(names, caller="purge", validate=False)


class MemoryFeatureStore:
    """In-memory feature store with zero optional dependencies."""

    __slots__ = ("_data",)

    def __init__(self) -> None:
        self._data: dict[tuple[str, str], Any] = {}

    def peek(self, name: str, scope_key: str) -> tuple[bool, Any]:
        """Synchronously inspect a stored value (used by FeatureFake)."""
        key = (name, scope_key)
        if key not in self._data:
            return False, None
        return True, copy_value(self._data[key])

    def set_sync(self, name: str, scope_key: str, value: Any) -> None:
        """Synchronously write a stored value (used by FeatureFake)."""
        self._data[(name, scope_key)] = copy_value(value)

    async def add(self, name: str, scope_key: str, value: Any) -> bool:
        if (name, scope_key) in self._data:
            return False
        self.set_sync(name, scope_key, value)
        return True

    def delete_sync(self, name: str, scope_key: str) -> None:
        """Synchronously delete a stored value (used by FeatureFake)."""
        self._data.pop((name, scope_key), None)

    async def get(self, name: str, scope_key: str) -> tuple[bool, Any]:
        return self.peek(name, scope_key)

    async def get_many(self, pairs: Sequence[tuple[str, str]]) -> dict[tuple[str, str], Any]:
        return {pair: copy_value(self._data[pair]) for pair in pairs if pair in self._data}

    async def set(self, name: str, scope_key: str, value: Any) -> None:
        self.set_sync(name, scope_key, value)

    def update_all_sync(self, name: str, value: Any) -> int:
        """Synchronously overwrite every stored value of ``name`` (used by FeatureFake)."""
        keys = [k for k in self._data if k[0] == name]
        for key in keys:
            self._data[key] = copy_value(value)
        return len(keys)

    async def update_all(self, name: str, value: Any) -> int:
        return self.update_all_sync(name, value)

    async def delete(self, name: str, scope_key: str) -> None:
        self.delete_sync(name, scope_key)

    async def purge(self, names: Sequence[str] | None = None) -> int:
        name_list = _normalize_purge_names(names)
        if name_list is None:
            count = len(self._data)
            self._data.clear()
            return count
        target = set(name_list)
        to_delete = [k for k in self._data if k[0] in target]
        for k in to_delete:
            del self._data[k]
        return len(to_delete)

    async def stored_names(self) -> list[str]:
        return sorted({name for name, _ in self._data})


async def create_features_table(schema: Any, *, table: str = "features") -> None:
    """Create the ``features`` table with a unique ``(name, scope)`` constraint."""
    from karu.db.dialect import validate_identifier

    tbl = validate_identifier(table)
    if await schema.has_table(tbl):
        return

    def _features_bp(bp: Any) -> None:
        bp.id()
        bp.string("name", 255)
        bp.string("scope", 255)
        bp.text("value_json")
        bp.timestamps_tz()
        bp.unique(("name", "scope"))

    await schema.create(tbl, _features_bp)


def features_migration(
    *,
    name: str = "0000_create_features_table",
    table: str = "features",
) -> Any:
    """Return a forward-only ``Migration`` that creates the ``features`` table."""
    from karu.db.dialect import validate_identifier
    from karu.migrate import Migration

    tbl = validate_identifier(table)

    async def _up(schema: Any) -> None:
        await create_features_table(schema, table=tbl)

    return Migration(name=name, up=_up)


class DatabaseFeatureStore:
    """SQLite/PostgreSQL feature store backed by a ``features`` table.

    Accepts either a ``DB`` instance or a Karu ``App`` (resolving ``app.db`` on demand) and
    lazily imports ``karu.db`` inside async methods so base imports never load SQLAlchemy.
    """

    def __init__(
        self,
        db: Any,
        *,
        table: str = "features",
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
            f"Features table missing ({self._table}); "
            "add `features_migration()` to Options.migrations or call "
            "`await create_features_table(schema)` in a migration."
        )
        with missing_table_hint([self._table], hint):
            result: T = await op
            return result

    async def get(self, name: str, scope_key: str) -> tuple[bool, Any]:
        row: dict[str, Any] | None = await self._hint(
            self._resolve_db()
            .table(self._table)
            .select("value_json")
            .where("name", name)
            .where("scope", bounded_key(scope_key))
            .use_writer()
            .first()
        )
        if row is None:
            return False, None
        return True, decode_json(str(row["value_json"]))

    async def get_many(self, pairs: Sequence[tuple[str, str]]) -> dict[tuple[str, str], Any]:
        asked = {(name, bounded_key(scope_key)): (name, scope_key) for name, scope_key in pairs}
        if not asked:
            return {}
        rows: list[dict[str, Any]] = await self._hint(
            self._resolve_db()
            .table(self._table)
            .select("name", "scope", "value_json")
            .where_in("name", sorted({name for name, _scope in asked}))
            .where_in("scope", sorted({scope for _name, scope in asked}))
            .use_writer()
            .get()
        )
        found = {(str(row["name"]), str(row["scope"])): row["value_json"] for row in rows}
        return {asked[key]: decode_json(str(text)) for key, text in found.items() if key in asked}

    def _record(self, name: str, scope_key: str, value: Any) -> dict[str, Any]:
        now = self._now()
        return {
            "name": name,
            "scope": bounded_key(scope_key),
            "value_json": encode_json_str(value),
            "created_at": now,
            "updated_at": now,
        }

    async def set(self, name: str, scope_key: str, value: Any) -> None:
        await self._hint(
            self._resolve_db()
            .table(self._table)
            .upsert(
                [self._record(name, scope_key, value)],
                ["name", "scope"],
                ["value_json", "updated_at"],
            )
        )

    async def add(self, name: str, scope_key: str, value: Any) -> bool:
        inserted = await self._hint(
            self._resolve_db()
            .table(self._table)
            .upsert([self._record(name, scope_key, value)], ["name", "scope"])
        )
        return bool(inserted.rowcount == 1)

    async def update_all(self, name: str, value: Any) -> int:
        updated: int = await self._hint(
            self._resolve_db()
            .table(self._table)
            .where("name", name)
            .update({"value_json": encode_json_str(value), "updated_at": self._now()})
        )
        return max(0, int(updated))

    async def delete(self, name: str, scope_key: str) -> None:
        await self._hint(
            self._resolve_db()
            .table(self._table)
            .where("name", name)
            .where("scope", bounded_key(scope_key))
            .delete()
        )

    async def purge(self, names: Sequence[str] | None = None) -> int:
        name_list = _normalize_purge_names(names)
        if name_list is None:
            deleted: int = await self._hint(self._resolve_db().table(self._table).delete())
            return max(0, int(deleted))
        if not name_list:
            return 0
        deleted_named: int = await self._hint(
            self._resolve_db().table(self._table).where_in("name", name_list).delete()
        )
        return max(0, int(deleted_named))

    async def stored_names(self) -> list[str]:
        rows: list[dict[str, Any]] = await self._hint(
            self._resolve_db().table(self._table).select("name").distinct().use_writer().get()
        )
        return sorted({str(r["name"]) for r in rows})
