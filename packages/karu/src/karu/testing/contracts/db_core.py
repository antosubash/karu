"""Reusable transaction, savepoint, JSON/Decimal, listener, and replica contracts."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from karu._internal.json import UNSET, SecretStr, Sometimes
from karu._internal.scope import enter_unit
from karu.db import (
    DB,
    JSON,
    BaseTransactionObserver,
    QueryEvent,
    TransactionConcurrencyError,
    values,
    writer,
)
from karu.schema import Schema
from karu.testing.contracts._helpers import require_capability

__all__ = [
    "contract_json_decimal_and_listeners",
    "contract_replicas_and_sticky",
    "contract_transactions_and_savepoints",
]


class _RecordingObserver(BaseTransactionObserver):
    def __init__(self) -> None:
        self.events: list[str] = []

    def on_commit(self) -> None:
        self.events.append("commit")

    def on_rollback(self) -> None:
        self.events.append("rollback")

    def on_savepoint(self) -> None:
        self.events.append("savepoint")

    def on_release(self) -> None:
        self.events.append("release")


@dataclass(frozen=True, slots=True)
class _PayloadRow:
    name: str
    optional_field: Sometimes[str]
    _karu_internal: str = "skip"


class _DummyApp:
    """Minimal App stand-in for UnitScope sticky-routing contract checks."""

    def __init__(self, db: DB) -> None:
        self.db = db


async def contract_transactions_and_savepoints(db: DB) -> None:
    """Verify commit/rollback, savepoint callback merging, observers, and concurrency guard."""
    schema = Schema(db)
    await schema.drop_if_exists("contract_tx")
    await schema.create("contract_tx", lambda t: (t.id(), t.string("label", 64)))

    # Outer commit drains after_commit AFTER tx scope is reset
    seen: list[tuple[str, bool]] = []
    obs = _RecordingObserver()
    async with db.transaction() as tx:
        db.active_tx() and tx.add_observer(obs)
        await db.table("contract_tx").insert({"label": "outer_commit"})
        tx.after_commit(lambda: seen.append(("outer", db.in_transaction())))
    require_capability(seen == [("outer", False)], f"after_commit ran inside tx or missed: {seen}")
    require_capability(obs.events == ["commit"], f"unexpected observer events: {obs.events}")

    # Outer rollback discards row and after_commit
    rolled_cb: list[str] = []
    obs_rb = _RecordingObserver()
    with suppress(RuntimeError):
        async with db.transaction() as tx:
            tx.add_observer(obs_rb)
            await db.table("contract_tx").insert({"label": "outer_rb"})
            tx.after_commit(lambda: rolled_cb.append("bad"))
            raise RuntimeError("abort outer")
    require_capability(rolled_cb == [], "rolled-back after_commit must not run")
    require_capability(
        obs_rb.events == ["rollback"], f"unexpected rollback observer events: {obs_rb.events}"
    )

    # Nested savepoint rollback discards inner callback, keeps outer
    sp_events: list[str] = []
    obs_sp = _RecordingObserver()
    async with db.transaction() as outer:
        outer.add_observer(obs_sp)
        await db.table("contract_tx").insert({"label": "sp_outer"})
        outer.after_commit(lambda: sp_events.append("outer"))
        with suppress(RuntimeError):
            async with db.transaction() as inner:
                await db.table("contract_tx").insert({"label": "sp_inner_rb"})
                inner.after_commit(lambda: sp_events.append("inner_rb"))
                raise RuntimeError("abort inner")
        async with db.transaction() as inner_ok:
            await db.table("contract_tx").insert({"label": "sp_inner_ok"})
            inner_ok.after_commit(lambda: sp_events.append("inner_ok"))
        require_capability(sp_events == [], "after_commit must not fire before outer commit")
    require_capability(
        sp_events == ["outer", "inner_ok"], f"unexpected savepoint callbacks: {sp_events}"
    )
    require_capability(
        obs_sp.events == ["savepoint", "rollback", "savepoint", "release", "commit"],
        f"unexpected savepoint observer sequence: {obs_sp.events}",
    )

    labels = await db.table("contract_tx").order_by("label").pluck("label")
    require_capability(
        labels == ["outer_commit", "sp_inner_ok", "sp_outer"],
        f"unexpected persisted labels: {labels}",
    )

    # TransactionConcurrencyError guard
    async with db.transaction() as tx:
        hit_guard = False
        try:
            with tx.acquire_guard(), tx.acquire_guard():
                pass
        except TransactionConcurrencyError:
            hit_guard = True
        require_capability(
            hit_guard, "expected TransactionConcurrencyError on re-entrant acquire_guard"
        )

        async def _op() -> list[dict[str, Any]]:
            return await db.table("contract_tx").get()

        results = await asyncio.gather(_op(), _op(), return_exceptions=True)
        # Either completes sequentially or raises TransactionConcurrencyError; never corrupts state.
        for item in results:
            if isinstance(item, BaseException):
                require_capability(
                    isinstance(item, TransactionConcurrencyError),
                    f"unexpected concurrent tx error: {item!r}",
                )


async def contract_json_decimal_and_listeners(db: DB) -> None:
    """Verify JSON secret fail-closed, Sometimes UNSET omission, Decimal, and QueryListener."""
    events: list[QueryEvent] = []
    db.on_query(events.append)

    schema = Schema(db)
    await schema.drop_if_exists("contract_types")
    await schema.create(
        "contract_types",
        lambda t: (
            t.id(),
            t.decimal("amount", precision=12, scale=2),
            t.jsonb("payload"),
        ),
    )

    extracted = values(_PayloadRow(name="alpha", optional_field=Sometimes(UNSET)))
    require_capability(
        extracted == {"name": "alpha"}, f"UNSET/_karu_* omission failed: {extracted}"
    )

    refused = False
    try:
        JSON({"token": SecretStr("top-secret")}).to_db_value()
    except TypeError:
        refused = True
    require_capability(refused, "JSON must fail closed when serializing SecretStr")

    amount = Decimal("12345.67")
    amount_param: Any = str(amount) if db.dialect.name == "sqlite" else amount
    await db.table("contract_types").insert(
        {"amount": amount_param, "payload": JSON({"ok": True, "nested": {"n": 7}})}
    )
    row = await db.table("contract_types").first()
    require_capability(row is not None, "expected inserted contract_types row")
    require_capability(
        Decimal(str(row["amount"])) == amount, f"Decimal round-trip failed: {row['amount']!r}"
    )
    decoded = JSON.from_db_value(row["payload"]).value
    require_capability(
        decoded == {"ok": True, "nested": {"n": 7}}, f"JSON round-trip failed: {decoded!r}"
    )
    require_capability(len(events) >= 2, "expected QueryListener to record executed statements")


async def contract_replicas_and_sticky(db: DB) -> None:
    """Verify replica routing before write, sticky primary after write, and writer() override."""
    require_capability(
        bool(db.read_engines), "contract_replicas_and_sticky requires at least one read replica"
    )
    schema = Schema(db)
    await schema.drop_if_exists("contract_sticky")
    await schema.create("contract_sticky", lambda t: (t.id(), t.string("name", 80)))
    await db.table("contract_sticky").insert({"name": "seed"})

    events: list[QueryEvent] = []
    db.on_query(events.append)
    app = _DummyApp(db)

    async with enter_unit(app):
        events.clear()
        await db.table("contract_sticky").get()
        require_capability(events[-1].is_replica is True, "read before write must route to replica")

        events.clear()
        with writer(db):
            await db.table("contract_sticky").get()
        require_capability(events[-1].is_replica is False, "writer() read must route to primary")

        events.clear()
        await db.table("contract_sticky").insert({"name": "fresh"})
        require_capability(events[-1].is_replica is False, "write must route to primary")

        events.clear()
        await db.table("contract_sticky").get()
        require_capability(
            events[-1].is_replica is False,
            "read after write in same UnitScope must stick to primary",
        )

    async with enter_unit(app):
        events.clear()
        await db.table("contract_sticky").get()
        require_capability(
            events[-1].is_replica is True,
            "read in a fresh UnitScope must return to replica routing",
        )
