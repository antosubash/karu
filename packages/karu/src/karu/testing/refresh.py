"""Per-test transactional database refresh and one-shot seeding helpers."""

from __future__ import annotations

import contextlib
from collections.abc import Sequence
from typing import Any

from karu._internal.scope import current_unit

__all__ = ["RefreshDatabase", "seed_once"]


class _RollbackRefresh(BaseException):
    """Internal sentinel guaranteeing RefreshDatabase always rolls back on exit."""


def _resolve_app_and_db(app_or_db: Any) -> tuple[Any | None, Any]:
    if hasattr(app_or_db, "app") and hasattr(app_or_db, "command"):
        app = app_or_db.app
        return app, app.db
    if hasattr(app_or_db, "migrator") and hasattr(app_or_db, "seeder"):
        return app_or_db, app_or_db.db
    return None, app_or_db


async def seed_once(
    app_or_db: Any,
    *,
    seeders: Sequence[Any] | None = None,
    mute_events: bool = False,
) -> list[str]:
    """Run seeders at most once per DB instance (tracked on db._karu_seeded)."""
    if (require := getattr(app_or_db, "_require_fakes_entered", None)) is not None:
        require()  # seeders must not reach the real service a forgotten ``with`` left in place
    app, db = _resolve_app_and_db(app_or_db)
    if getattr(db, "_karu_seeded", False):
        return []
    if seeders is not None:
        from karu.seed.seeder import SeedRunner

        events = app.events if app is not None else None
        runner = SeedRunner(db, seeders, mute_events=mute_events, events=events, app=app)
    elif app is not None:
        runner = app.seeder(mute_events=mute_events)
    else:
        db._karu_seeded = True
        return []
    ran = await runner.run()
    db._karu_seeded = True
    return ran


async def _migrate(app: Any, db: Any, migrations: Sequence[Any] | None, *, fresh: bool) -> None:
    """Run pending migrations once per DB; ``fresh`` drops every table first (once per DB)."""
    if fresh and not getattr(db, "_karu_fresh", False):
        from karu.config.env import is_production_env

        env = getattr(getattr(getattr(app, "config", None), "app", None), "env", "")
        if is_production_env(env):
            raise RuntimeError(
                "RefreshDatabase(fresh=True) drops every table and refuses APP_ENV=production; "
                "point DB_URL at a dedicated test database."
            )
    elif getattr(db, "_karu_migrated", False):
        return
    if migrations is not None:
        from karu.migrate.migration import Migrator

        migrator: Any = Migrator(db, migrations)
    elif app is not None:
        migrator = app.migrator()
    else:
        migrator = None
    if migrator is not None:
        await (migrator.fresh() if fresh else migrator.run())
    db._karu_migrated = True
    if fresh:
        db._karu_fresh = True


class RefreshDatabase:
    """Async context manager wrapping each test in a rolled-back primary transaction.

    With a ``TestClient``/``App`` target it also enters ``app.scope()`` for the block (unless one
    is already active or ``scope=False``), so models and factories work in the test body.
    ``fresh=True`` drops all tables and re-runs migrations on first use of each database.
    """

    entered = False
    helper = "refresh_database"

    def never_entered(self) -> str:
        return (
            "client.refresh_database() was never entered, so nothing was migrated or rolled back. "
            "Write `async with client.refresh_database():`."
        )

    def __init__(
        self,
        app_or_db: Any,
        *,
        seed: bool = False,
        statement_savepoints: bool = True,
        migrations: Sequence[Any] | None = None,
        seeders: Sequence[Any] | None = None,
        fresh: bool = False,
        scope: bool = True,
    ) -> None:
        self._target = app_or_db
        self._seed = seed
        self._statement_savepoints = statement_savepoints
        self._migrations = migrations
        self._seeders = seeders
        self._fresh = fresh
        self._bind_scope = scope
        self._app: Any = None
        self._scope_cm: Any = None
        self._tx_cm: Any = None
        self._tx: Any = None
        self._test_tx_token: Any = None

    async def __aenter__(self) -> Any:
        from karu.db.tx_context import bind_test_tx

        self.entered = True
        app, db = _resolve_app_and_db(self._target)
        self._app = app
        db.strip_replicas()
        await _migrate(app, db, self._migrations, fresh=self._fresh)
        if self._seed:
            await seed_once(self._target, seeders=self._seeders)
        self._tx_cm = db.transaction()
        tx = await self._tx_cm.__aenter__()
        tx.as_committed = True
        tx.statement_savepoints = self._statement_savepoints
        self._tx = tx
        self._test_tx_token = bind_test_tx(db.identity, tx)
        if self._bind_scope and app is not None and current_unit() is None:
            # Entered after binding the test tx so the scope's model calls use it.
            scope_cm = app.scope()
            await scope_cm.__aenter__()
            self._scope_cm = scope_cm
        return tx

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        scope_cm, self._scope_cm = self._scope_cm, None
        app, self._app = self._app, None
        try:
            wait_bg = getattr(app, "wait_background", None)
            if callable(wait_bg):
                with contextlib.suppress(Exception):
                    await wait_bg(timeout=5.0)
        finally:
            try:
                if scope_cm is not None:
                    await scope_cm.__aexit__(exc_type, exc, tb)
            finally:
                await self._rollback(exc_type, exc, tb)
        return False

    async def _rollback(self, exc_type: Any, exc: Any, tb: Any) -> None:
        from karu.db.tx_context import reset_test_tx

        tx_cm, self._tx_cm = self._tx_cm, None
        tx, self._tx = self._tx, None
        test_tok, self._test_tx_token = self._test_tx_token, None
        if tx is not None:
            tx.closed = True
        try:
            if tx_cm is None:
                return
            turn_cm = tx.turn() if tx is not None else contextlib.nullcontext()
            async with turn_cm:
                if exc_type is None:
                    try:
                        await tx_cm.__aexit__(_RollbackRefresh, _RollbackRefresh(), None)
                    except _RollbackRefresh:
                        return
                    return
                await tx_cm.__aexit__(exc_type, exc, tb)
        finally:
            if test_tok is not None:
                reset_test_tx(test_tok)
