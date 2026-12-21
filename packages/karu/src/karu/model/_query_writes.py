"""Bulk write methods (update/delete/restore/increment) mixed into ModelQuery."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from karu.date import now as date_now
from karu.model._helpers import apply_soft_delete
from karu.model.hydrate import dehydrate_update

__all__ = ["QueryWritesMixin"]


class QueryWritesMixin:
    """Mass-update / delete the rows matched by a ModelQuery (no per-model events or hooks).

    Like Laravel's ``Model::where(...)->update()`` these run one SQL statement: field names
    map to columns, encrypted / JSON fields are encoded, ``updated_at`` is touched, and
    soft-delete models are soft deleted.
    """

    __slots__ = ()

    def _write_query(self, mode: str | None = None) -> Any:
        me: Any = self
        if mode is None:
            return me._effective_query().use_writer()
        return apply_soft_delete(me.base, me.spec, mode=mode).use_writer()

    def _touch(self, payload: dict[str, Any], now: Any) -> dict[str, Any]:
        me: Any = self
        spec = me.spec
        if spec.updated_at_field is not None:
            payload.setdefault(spec.field_to_column[spec.updated_at_field], now)
        return payload

    async def update(self, values: Mapping[str, Any]) -> int:
        """UPDATE every matched row with values (field or column names); return rows affected."""
        me: Any = self
        spec = me.spec
        unknown = [
            k for k in values if k not in spec.field_to_column and k not in spec.column_to_field
        ]
        if unknown or spec.pk_field in values:
            bad = unknown or [spec.pk_field]
            raise ValueError(f"{spec.model_cls.__name__}.update(): cannot set {bad!r}.")
        payload = dehydrate_update(values, spec, now=date_now(), encrypter=me._encrypter)
        if not payload:
            return 0
        return int(await self._write_query().update(payload))

    async def delete(self) -> int:
        """Soft delete matched rows when the model uses soft deletes, else delete them."""
        me: Any = self
        spec = me.spec
        if spec.deleted_at_field is None:
            return int(await self._write_query().delete())
        now = date_now()
        payload = self._touch({spec.field_to_column[spec.deleted_at_field]: now}, now)
        return int(await self._write_query().update(payload))

    async def force_delete(self) -> int:
        """Permanently delete matched rows (honours with_trashed() / only_trashed())."""
        return int(await self._write_query().delete())

    async def restore(self) -> int:
        """Clear deleted_at on matched *trashed* rows; return rows restored."""
        me: Any = self
        spec = me.spec
        if spec.deleted_at_field is None:
            raise ValueError(f"{spec.model_cls.__name__} does not support soft deletes.")
        payload = self._touch({spec.field_to_column[spec.deleted_at_field]: None}, date_now())
        return int(await self._write_query("only").update(payload))

    async def increment(
        self, field: str, amount: int | float | Decimal = 1, extra: Mapping[str, Any] | None = None
    ) -> int:
        """Atomically add amount to field (``col = col + amount``) on matched rows."""
        me: Any = self
        spec = me.spec
        col = spec.field_to_column.get(field, field)
        payload = dehydrate_update(dict(extra or {}), spec, now=date_now(), encrypter=me._encrypter)
        return int(await self._write_query().increment(col, amount, payload or None))

    async def decrement(
        self, field: str, amount: int | float | Decimal = 1, extra: Mapping[str, Any] | None = None
    ) -> int:
        """Atomically subtract amount from field on matched rows."""
        return await self.increment(field, -amount, extra)
