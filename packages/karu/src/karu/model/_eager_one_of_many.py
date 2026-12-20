"""Window-function eager loader for HasOneOfMany (1 row per parent)."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from karu.db import DB
from karu.db.dialect import validate_identifier
from karu.db.query_clauses import col_ref
from karu.db.query_reads import query_has_raw_expr
from karu.model.hydrate import hydrate_row
from karu.model.meta import model_spec
from karu.model.relations import HasOneOfMany

__all__ = ["load_has_one_of_many_rows"]

_ROW_NUM_ALIAS = "__karu_rn"


def _order_exprs(
    db: DB,
    table: str,
    desc: HasOneOfMany,
    extra_orders: Sequence[Any],
    pk_column: str,
) -> list[Any]:
    order_col = validate_identifier(desc.order_by)
    direction = desc.direction.strip().lower()
    if direction not in ("asc", "desc"):
        raise ValueError(f"Invalid sort direction: {desc.direction!r}")

    def _to_sa(col: Any, dir_name: str) -> Any:
        expr = col_ref(db.registry, table, col)
        return expr.desc() if dir_name == "desc" else expr.asc()

    seen: set[str] = set()
    exprs: list[Any] = []
    for clause in extra_orders:
        if isinstance(clause.col, str):
            bare = clause.col.split(".")[-1]
            if bare in seen:
                continue
            seen.add(bare)
        exprs.append(_to_sa(clause.col, clause.direction))
    if order_col.split(".")[-1] not in seen:
        seen.add(order_col.split(".")[-1])
        exprs.append(_to_sa(order_col, direction))
    if pk_column not in seen:
        exprs.append(_to_sa(pk_column, direction))
    return exprs


async def load_has_one_of_many_rows(
    target_cls: type[Any],
    mq: Any,
    fk: str,
    desc: HasOneOfMany,
    db: DB,
    force_writer: bool,
    encrypter: Any = None,
) -> list[Any]:
    """Fetch at most one child row per parent using ROW_NUMBER() windowing."""
    eff = mq._effective_query()
    t_spec = model_spec(target_cls)
    direction = desc.direction.strip().lower()
    if direction not in ("asc", "desc"):
        raise ValueError(f"Invalid sort direction: {desc.direction!r}")
    if (
        eff._distinct
        or eff._for_update
        or eff._limit is not None
        or eff._offset is not None
        or eff.unions
        or eff.joins
    ):

        def _qual(col: str) -> str:
            return col if "." in col else f"{t_spec.table}.{col}"

        existing_cols = {_qual(c.col) for c in eff.orders if isinstance(c.col, str)}
        fb_q = mq
        if _qual(desc.order_by) not in existing_cols:
            fb_q = fb_q.order_by(desc.order_by, direction)
            existing_cols.add(_qual(desc.order_by))
        if _qual(t_spec.pk_column) not in existing_cols:
            fb_q = fb_q.order_by(t_spec.pk_column, direction)
        return list(await fb_q.get())

    order_exprs = _order_exprs(db, t_spec.table, desc, eff.orders, t_spec.pk_column)
    fk_expr = col_ref(db.registry, t_spec.table, fk)
    rn_expr = (
        sa.func.row_number().over(partition_by=fk_expr, order_by=order_exprs).label(_ROW_NUM_ALIAS)
    )
    inner_q = dataclasses.replace(eff, orders=(), _limit=None, _offset=None)
    if eff.columns:
        base_cols: tuple[Any, ...] = tuple(
            col_ref(db.registry, t_spec.table, c) for c in eff.columns
        )
    else:
        base_cols = (sa.literal_column("*"),)
    subq = inner_q.to_select(override_select=(*base_cols, rn_expr)).subquery("__karu_rn_sub")
    stmt = sa.select(sa.literal_column("*")).select_from(subq).where(subq.c[_ROW_NUM_ALIAS] == 1)

    async def _run(conn: Any) -> list[dict[str, Any]]:
        rows = (await conn.execute(stmt)).mappings().all()
        cleaned: list[dict[str, Any]] = []
        for row in rows:
            data = dict(row)
            data.pop(_ROW_NUM_ALIAS, None)
            cleaned.append(data)
        return cleaned

    raw_rows = await db._run_read(
        _run,
        sql_hint=str(stmt),
        force_writer=force_writer or eff._force_writer,
        retry_safe=not query_has_raw_expr(eff),
    )
    items = [hydrate_row(target_cls, row, db=db, encrypter=encrypter) for row in raw_rows]
    return await mq._post_hydrate(items)
