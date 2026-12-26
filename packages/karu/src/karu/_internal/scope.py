"""ContextVar-backed UnitScope, separate _tx_scope, and COW log attributes."""

from __future__ import annotations

import contextlib
import contextvars
import inspect
import sys
from collections.abc import AsyncGenerator, Awaitable, Generator
from typing import TYPE_CHECKING, Any

from karu._internal.clock import FrozenClock, SystemClock
from karu._internal.errors import ScopeError
from karu._internal.lifecycle import FinishCallback, Finisher, OnceStore, reset_computing_chain
from karu._internal.protocols import Clock, ErrorReporterProtocol, TransactionScopeProtocol

if TYPE_CHECKING:
    from karu.app import App

type LogAttrs = tuple[tuple[str, Any], ...]

DB_STICKY_PREFIX = "karu_db_sticky:"
DB_STICKY_ALL_KEY = "*"
DB_STICKY_ALL_EXTRA = f"{DB_STICKY_PREFIX}{DB_STICKY_ALL_KEY}"
# Stays set once a user has been bound to the unit, also after with_user() has ended.
USER_WAS_BOUND_EXTRA = "karu.user_was_bound"

__all__ = [
    "DB_STICKY_ALL_EXTRA",
    "DB_STICKY_ALL_KEY",
    "DB_STICKY_PREFIX",
    "USER_WAS_BOUND_EXTRA",
    "FinishCallback",
    "Finisher",
    "FrozenClock",
    "LogAttrs",
    "OnceStore",
    "SystemClock",
    "UnitScope",
    "after_commit",
    "after_commit_callbacks",
    "all_tenants",
    "bind_tx",
    "change_locale",
    "chosen_locale",
    "create_background_context",
    "current_app",
    "current_tx",
    "current_unit",
    "drop_cow_attrs",
    "enter_unit",
    "get_attr_without_masking",
    "get_hidden_log_attrs",
    "get_log_attrs",
    "ignores_tenants",
    "is_after_commit",
    "is_tx_suppressed",
    "isolate_task_tx",
    "iter_loaded_tx_map_vars",
    "merge_cow_attrs",
    "override_locale",
    "reading_from_primary",
    "reads_from_primary",
    "require_app",
    "require_unit",
    "reset_tx",
    "set_hidden_log_attrs",
    "set_log_attrs",
    "snapshot_for_finish",
    "without_transaction",
]


class UnitScope:
    """Isolated per-unit-of-work state stored in a single ContextVar."""

    __slots__ = (
        "app", "clock", "extras", "finisher", "locale", "once", "request", "started_at",
    )  # fmt: skip

    def __init__(
        self,
        app: Any,
        *,
        clock: Clock | None = None,
        finisher: Finisher | None = None,
        once: OnceStore | None = None,
        request: Any = None,
        locale: str | None = None,
    ) -> None:
        self.app = app
        self.clock: Clock = clock if clock is not None else SystemClock()
        self.started_at = self.clock.now()
        self.once: OnceStore | None = once
        self.finisher: Finisher | None = finisher
        self.request: Any = request
        self.locale: str | None = locale
        self.extras: dict[str, Any] | None = None

    def ensure_once(self) -> OnceStore:
        if self.once is None:
            self.once = OnceStore()
        return self.once

    def get_extra(self, key: str, default: Any = None) -> Any:
        if self.extras is None:
            return default
        return self.extras.get(key, default)

    def set_extra(self, key: str, value: Any) -> None:
        if self.extras is None:
            self.extras = {}
        self.extras[key] = value


_unit_scope: contextvars.ContextVar[UnitScope | None] = contextvars.ContextVar(
    "karu_unit_scope", default=None
)
_tx_scope: contextvars.ContextVar[TransactionScopeProtocol | None] = contextvars.ContextVar(
    "karu_tx_scope", default=None
)
_tx_suppressed: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "karu_tx_suppressed", default=False
)
_primary_reads: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "karu_db_primary_reads", default=frozenset()
)
_log_attrs: contextvars.ContextVar[LogAttrs] = contextvars.ContextVar("karu_log_attrs", default=())
_hidden_log_attrs: contextvars.ContextVar[LogAttrs] = contextvars.ContextVar(
    "karu_hidden_log_attrs", default=()
)
# A temporary language (``use_locale``). It is not a UnitScope slot because sibling tasks share
# the UnitScope, and one task's switch must not leak into another.
_locale_override: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "karu_locale_override", default=None
)


_committed: contextvars.ContextVar[bool] = contextvars.ContextVar("karu_committed", default=False)
_all_tenants: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "karu_all_tenants", default=False
)


def is_after_commit() -> bool:
    """Whether the data is committed and this runs as a callback of that commit."""
    return _committed.get()


@contextlib.contextmanager
def after_commit_callbacks(running: bool = True) -> Generator[None]:
    """Mark the block as after-commit callbacks, or with ``False`` as a unit of work of its own."""
    token = _committed.set(running)
    try:
        yield
    finally:
        _committed.reset(token)


@contextlib.contextmanager
def all_tenants() -> Generator[None]:
    """Reach the rows of every tenant in the block, for models with ``orm.TenantOwned``.

    Jobs, background work and callbacks that the block starts don't inherit this.
    """
    token = _all_tenants.set(True)
    try:
        yield
    finally:
        _all_tenants.reset(token)


def ignores_tenants() -> bool:
    """Return whether this runs inside ``all_tenants()``."""
    return _all_tenants.get()


def current_unit() -> UnitScope | None:
    return _unit_scope.get()


def require_unit(fn_name: str, *, hint: str | None = None) -> UnitScope:
    unit = _unit_scope.get()
    if unit is None:
        extra = f" or {hint}" if hint else ""
        raise ScopeError(
            f"{fn_name} requires an active Karu UnitScope, but none is bound to this task. "
            "Requests, commands and jobs have one; in scripts, ticks or hooks use "
            f"`async with app.scope(): ...` (`client.scope()` in tests){extra}."
        )
    return unit


@contextlib.contextmanager
def reading_from_primary(key: str = DB_STICKY_ALL_KEY) -> Generator[None]:
    """Send reads of the database with this identity, or of all, to the primary.

    ``karu.db.writer()`` is the public form; this one works without SQLAlchemy installed.
    """
    token = _primary_reads.set(_primary_reads.get() | {key})
    try:
        yield
    finally:
        _primary_reads.reset(token)


def reads_from_primary(db_identity: str) -> bool:
    """Return True inside ``reading_from_primary()`` for this database."""
    return not _primary_reads.get().isdisjoint((DB_STICKY_ALL_KEY, db_identity))


def current_app() -> App | None:
    """Return the active ``App`` or ``None`` outside a UnitScope (handlers: ``require_app``)."""
    unit = _unit_scope.get()
    return unit.app if unit is not None else None


def require_app(fn_name: str = "require_app()", *, hint: str | None = None) -> App:
    """Return the active ``App`` (handler-facing); ``ScopeError`` if no UnitScope is active."""
    return require_unit(fn_name, hint=hint).app


def current_tx() -> TransactionScopeProtocol | None:
    return _tx_scope.get()


def bind_tx(
    tx: TransactionScopeProtocol | None,
) -> contextvars.Token[TransactionScopeProtocol | None]:
    return _tx_scope.set(tx)


def reset_tx(token: contextvars.Token[TransactionScopeProtocol | None]) -> None:
    _tx_scope.reset(token)


def is_tx_suppressed() -> bool:
    return _tx_suppressed.get()


@contextlib.contextmanager
def without_transaction() -> Generator[None]:
    """Temporarily clear the active transaction scope inside the current task."""
    token = _tx_scope.set(None)
    suppressed_token = _tx_suppressed.set(True)
    try:
        yield
    finally:
        _tx_suppressed.reset(suppressed_token)
        _tx_scope.reset(token)


def after_commit(fn: FinishCallback) -> Awaitable[Any] | Any | None:
    """Defer fn until the outermost tx commits, else run now and return its (awaitable) result."""
    tx = _tx_scope.get()
    if tx is not None:
        return tx.after_commit(_keep_locale(fn))
    return fn()


def _keep_locale(fn: FinishCallback) -> FinishCallback:
    """Run ``fn`` in the language of the ``use_locale`` block that is active now, if any."""
    locale = _locale_override.get()
    if locale is None:
        return fn

    async def finish(result: Awaitable[Any]) -> Any:
        with override_locale(locale):
            return await result

    def run() -> Any:
        with override_locale(locale):
            result = fn()
        return finish(result) if inspect.isawaitable(result) else result

    return run


def chosen_locale() -> str | None:
    """Return the language picked for this unit of work, or ``None`` for the app's default."""
    override = _locale_override.get()
    if override is not None:
        return override
    unit = _unit_scope.get()
    return unit.locale if unit is not None else None


def change_locale(unit: UnitScope, locale: str) -> None:
    """Use ``locale`` for the rest of ``unit``, and of the ``use_locale`` block around the call."""
    unit.locale = locale
    if _locale_override.get() is not None:
        _locale_override.set(locale)


@contextlib.contextmanager
def override_locale(locale: str | None) -> Generator[None]:
    token = _locale_override.set(locale)
    try:
        yield
    finally:
        _locale_override.reset(token)


def get_log_attrs() -> LogAttrs:
    return _log_attrs.get()


def set_log_attrs(attrs: LogAttrs) -> contextvars.Token[LogAttrs]:
    return _log_attrs.set(attrs)


def get_hidden_log_attrs() -> LogAttrs:
    return _hidden_log_attrs.get()


def set_hidden_log_attrs(attrs: LogAttrs) -> contextvars.Token[LogAttrs]:
    return _hidden_log_attrs.set(attrs)


def merge_cow_attrs(existing: LogAttrs, updates: dict[str, Any]) -> LogAttrs:
    merged = dict(existing)
    merged.update(updates)
    return tuple(merged.items())


def drop_cow_attrs(existing: LogAttrs, keys: tuple[str, ...]) -> LogAttrs:
    if not keys:
        return existing
    drop = set(keys)
    return tuple((k, v) for k, v in existing if k not in drop)


def _loaded_db_tx_map_var() -> contextvars.ContextVar[Any] | None:
    tx_mod = sys.modules.get("karu.db.tx_context")
    return getattr(tx_mod, "_db_tx_map", None) if tx_mod is not None else None


def _clear_app_tx_state() -> None:
    if (db_map_var := _loaded_db_tx_map_var()) is not None:
        db_map_var.set(())
    tx_mod = sys.modules.get("karu.db.tx")
    if (turns_var := getattr(tx_mod, "_turns", None) if tx_mod is not None else None) is not None:
        turns_var.set(())


def iter_loaded_tx_map_vars() -> list[contextvars.ContextVar[Any]]:
    """Return loaded DB transaction-map ContextVars without importing sqlalchemy."""
    tx_mod = sys.modules.get("karu.db.tx_context")
    if tx_mod is None:
        return []
    return [
        v for n in ("_db_tx_map", "_test_tx_map") if (v := getattr(tx_mod, n, None)) is not None
    ]


def _clear_tx_maps() -> None:
    for var in iter_loaded_tx_map_vars():
        var.set(())


def _lookup_test_tx(app: Any) -> TransactionScopeProtocol | None:
    db, tx_mod = getattr(app, "_db", None), sys.modules.get("karu.db.tx_context")
    var = getattr(tx_mod, "_test_tx_map", None) if tx_mod is not None else None
    if db is None or var is None:
        return None
    identity = str(getattr(db, "identity", ""))
    found = next((v for k, v in var.get() if k == identity), None)
    if found is not None and getattr(found, "closed", False):
        return None
    return found


@contextlib.contextmanager
def isolate_task_tx() -> Generator[None]:
    """Leave any caller app transaction while preserving an active RefreshDatabase test tx."""
    tx_token = _tx_scope.set(None)
    db_map_var = _loaded_db_tx_map_var()
    db_map_tok = db_map_var.set(()) if db_map_var is not None else None
    try:
        yield
    finally:
        if db_map_var is not None and db_map_tok is not None:
            db_map_var.reset(db_map_tok)
        _tx_scope.reset(tx_token)


def snapshot_for_finish() -> contextvars.Context:
    """Copy the current ContextVar mapping with active and test DB tx maps cleared."""
    snap = contextvars.copy_context()
    snap.run(_tx_scope.set, None)
    snap.run(_committed.set, False)
    snap.run(_all_tenants.set, False)
    snap.run(_clear_tx_maps)
    return snap


def create_background_context(unit: UnitScope) -> contextvars.Context:
    """Build an isolated background context, leaving app tx state while keeping test tx state."""
    bg_unit = UnitScope(
        unit.app,
        clock=unit.clock,
        finisher=Finisher(),
        once=OnceStore(),
        request=None,
        locale=chosen_locale(),
    )
    snap = contextvars.copy_context()
    snap.run(_tx_scope.set, None)
    snap.run(_clear_app_tx_state)
    snap.run(_unit_scope.set, bg_unit)
    snap.run(_locale_override.set, None)
    snap.run(_committed.set, False)
    snap.run(_all_tenants.set, False)
    snap.run(reset_computing_chain)
    return snap


@contextlib.asynccontextmanager
async def enter_unit(
    app: Any,
    *,
    clock: Clock | None = None,
    with_finish: bool = True,
    request: Any = None,
    reporter: ErrorReporterProtocol | None = None,
    preserve_tx: bool = False,
) -> AsyncGenerator[UnitScope]:
    """Enter a new isolated UnitScope and drain/close its Finisher on exit."""
    resolved_clock = clock if clock is not None else getattr(app, "clock", None)
    finisher = Finisher() if with_finish else None
    unit = UnitScope(app, clock=resolved_clock, finisher=finisher, request=request)
    unit_token = _unit_scope.set(unit)
    next_tx = (
        _tx_scope.get() if preserve_tx else (None if is_tx_suppressed() else _lookup_test_tx(app))
    )
    tx_token = _tx_scope.set(next_tx)
    db_map_var = None if preserve_tx else _loaded_db_tx_map_var()
    db_map_tok = db_map_var.set(()) if db_map_var is not None else None
    locale_token = _locale_override.set(None)
    tenants_token = _all_tenants.set(False)
    log_token, hidden_token = _log_attrs.set(()), _hidden_log_attrs.set(())
    try:
        yield unit
    finally:
        try:
            if finisher is not None and not finisher.close_if_empty():
                resolved_reporter = reporter if reporter is not None else _find_reporter(app)
                await finisher.close(resolved_reporter)
        finally:
            _hidden_log_attrs.reset(hidden_token)
            _log_attrs.reset(log_token)
            _all_tenants.reset(tenants_token)
            _locale_override.reset(locale_token)
            if db_map_var is not None and db_map_tok is not None:
                db_map_var.reset(db_map_tok)
            _tx_scope.reset(tx_token)
            _unit_scope.reset(unit_token)


def _find_reporter(app: Any) -> ErrorReporterProtocol | None:
    reporter = getattr(app, "error_reporter", None)
    if reporter is None:
        return None
    if isinstance(reporter, ErrorReporterProtocol):
        return reporter
    return None


_MISSING: Any = object()


def get_attr_without_masking(obj: Any, attr: str, default: Any = None) -> Any:
    """Return ``obj.<attr>`` while letting AttributeError raised inside properties propagate."""
    if inspect.getattr_static(obj, attr, _MISSING) is _MISSING:
        return default
    return getattr(obj, attr)
