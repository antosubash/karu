"""Read and update the notifications that the ``database`` channel stored for one recipient."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from karu import dates as karu_date
from karu._internal.json import decode_json
from karu.notification.types import NotificationError, resolve_route

__all__ = ["NotificationInbox", "StoredNotification"]


@dataclass(frozen=True, slots=True)
class StoredNotification:
    """A row of the ``notifications`` table, with ``data`` decoded."""

    id: str
    type: str
    data: dict[str, Any]
    read_at: datetime | None
    created_at: datetime


class NotificationInbox:
    """One recipient's database notifications; no method reaches anyone else's."""

    def __init__(self, db: Any, table: str, notifiable: Any) -> None:
        notifiable_id = resolve_route(notifiable, "database")
        if notifiable_id is None:
            raise NotificationError(
                f"Cannot read database notifications: {type(notifiable).__qualname__} has no id."
            )
        self._db = db
        self._table = table
        self._type = type(notifiable).__qualname__
        self._id = str(notifiable_id)

    def _query(self, *, unread: bool = False) -> Any:
        query = (
            self._db.table(self._table)
            .where("notifiable_type", self._type)
            .where("notifiable_id", self._id)
        )
        return query.where_null("read_at") if unread else query

    async def get(
        self, *, unread: bool = False, limit: int = 50, offset: int = 0
    ) -> list[StoredNotification]:
        """Return notifications, newest first; ``unread=True`` leaves out the read ones."""
        if limit < 0 or offset < 0:
            raise ValueError("limit and offset must not be negative.")
        rows = await (
            self._query(unread=unread)
            .order_by("created_at", "desc")
            .order_by("id", "desc")
            .limit(limit)
            .offset(offset)
            .get()
        )
        return [_stored(row) for row in rows]

    async def count(self, *, unread: bool = False) -> int:
        return await self._query(unread=unread).count()

    async def mark_as_read(self, *ids: str) -> int:
        """Mark these notifications as read and return how many were unread before."""
        if not ids:
            return 0
        return await self._read(self._query(unread=True).where_in("id", ids))

    async def mark_all_as_read(self) -> int:
        return await self._read(self._query(unread=True))

    async def delete(self, *ids: str) -> int:
        """Delete these notifications and return how many there were."""
        if not ids:
            return 0
        return await self._query().where_in("id", ids).delete(idempotent=True)

    async def _read(self, query: Any) -> int:
        now = karu_date.now()
        return await query.update({"read_at": now, "updated_at": now}, idempotent=True)


def _stored(row: Mapping[str, Any]) -> StoredNotification:
    return StoredNotification(
        id=row["id"],
        type=row["type"],
        data=decode_json(row["data"]),
        read_at=row["read_at"],
        created_at=row["created_at"],
    )
