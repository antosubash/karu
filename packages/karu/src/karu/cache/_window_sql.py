"""SQL for the atomic fixed-window counter used by ``DatabaseStore.increment_window``."""

from __future__ import annotations

from karu.cache.store import Envelope, decode_envelope, encode_envelope_str, window_value
from karu.db.connection import DB
from karu.db.errors import DBError

__all__ = ["bump_window", "window_upsert_sql"]


def window_upsert_sql(table: str, *, postgres: bool) -> str:
    """Return an upsert that starts or bumps a window row and RETURNs its value and expiry.

    ``table`` must already be a validated identifier. Params: ``key``, ``fresh`` (new-window
    envelope JSON), ``reset_at`` (new-window expiry), and ``now``.
    """
    t = f'"{table}"'
    if postgres:
        bump = (
            f"jsonb_set({t}.value::jsonb, '{{v,count}}', to_jsonb("
            f"COALESCE(({t}.value::jsonb #>> '{{v,count}}')::bigint, 0) + 1))::text"
        )
    else:
        bump = (
            f"json_set({t}.value, '$.v.count', "
            f"COALESCE(json_extract({t}.value, '$.v.count'), 0) + 1)"
        )
    expired = f"({t}.expiration IS NULL OR {t}.expiration <= :now)"
    return (
        f'INSERT INTO {t} ("key", value, expiration) VALUES (:key, :fresh, :reset_at) '  # noqa: S608
        'ON CONFLICT ("key") DO UPDATE SET '
        f"value = CASE WHEN {expired} THEN excluded.value ELSE {bump} END, "
        f"expiration = CASE WHEN {expired} THEN excluded.expiration ELSE {t}.expiration END "
        "RETURNING value, expiration"
    )


async def bump_window(db: DB, table: str, key: str, ttl: float, now: float) -> tuple[int, float]:
    """Run the window upsert in a transaction and return ``(count, reset_at)``."""
    reset_at = now + max(0.001, float(ttl))
    fresh = encode_envelope_str(Envelope(window_value(1, reset_at), expires_at=reset_at))
    sql = window_upsert_sql(table, postgres=db.dialect.name == "postgresql")
    params = {"key": key, "fresh": fresh, "reset_at": reset_at, "now": now}
    async with db.transaction():
        row = await db.select_first(sql, params, force_writer=True)
    if row is None:
        raise DBError(f"increment_window on cache key {key!r} returned no row.")
    return int(decode_envelope(str(row["value"])).value["count"]), float(row["expiration"])
