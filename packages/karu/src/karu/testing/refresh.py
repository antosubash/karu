"""Per-test transactional database refresh and one-shot seeding helpers."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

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


class RefreshDatabase:
    """Async context manager wrapping each test in a rolled-back primary transaction."""

    def __init__(
        self,
        app_or_db: Any,
        *,
        seed: bool = False,
        statement_savepoints: bool = True,
        migrations: Sequence[Any] | None = None,
        seeders: Sequence[Any] | None = None,
    ) -> None:
        self._target = app_or_db
        self._seed = seed
        self._statement_savepoints = statement_savepoints
        self._migrations = migrations
        self._seeders = seeders
        self._tx_cm: Any = None
        self._test_tx_token: Any = None

    async def __aenter__(self) -> Any:
        from karu.db.tx_context import bind_test_tx

        app, db = _resolve_app_and_db(self._target)
        db.strip_replicas()
        if not getattr(db, "_karu_migrated", False):
            if self._migrations is not None:
                from karu.migrate.migration import Migrator

                await Migrator(db, self._migrations).run()
            elif app is not None:
                await app.migrator().run()
            db._karu_migrated = True
        if self._seed:
            await seed_once(self._target, seeders=self._seeders)
        self._tx_cm = db.transaction()
        tx = await self._tx_cm.__aenter__()
        tx.as_committed = True
        tx.statement_savepoints = self._statement_savepoints
        self._test_tx_token = bind_test_tx(db.identity, tx)
        return tx

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        from karu.db.tx_context import reset_test_tx

        tx_cm, self._tx_cm = self._tx_cm, None
        test_tok, self._test_tx_token = self._test_tx_token, None
        try:
            if tx_cm is None:
                return False
            if exc_type is None:
                try:
                    await tx_cm.__aexit__(_RollbackRefresh, _RollbackRefresh(), None)
                except _RollbackRefresh:
                    return False
                return False
            await tx_cm.__aexit__(exc_type, exc, tb)
            return False
        finally:
            if test_tok is not None:
                reset_test_tx(test_tok)
