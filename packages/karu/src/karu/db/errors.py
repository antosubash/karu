"""Database exception hierarchy, disconnect detection, and error translation."""

from __future__ import annotations

import sys
from collections.abc import Collection, Generator, Mapping
from contextlib import contextmanager
from types import MappingProxyType

from sqlalchemy.exc import (
    DataError,
    DBAPIError,
    InvalidRequestError,
    MultipleResultsFound,
    NoResultFound,
    OperationalError,
)
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from karu._internal.errors import BadRequestError, ConflictError, HttpError, KaruError
from karu._internal.errors import NotFoundError as HttpNotFoundError

__all__ = [
    "CheckViolationError",
    "ConnectionLostError",
    "DBError",
    "DialectCapabilityError",
    "ForeignKeyViolationError",
    "InvalidIdentifierError",
    "MultipleRowsError",
    "NotFoundError",
    "NotNullViolationError",
    "NulCharacterError",
    "TransactionConcurrencyError",
    "UniqueViolationError",
    "is_connection_lost",
    "is_database_away",
    "is_unusable_value",
    "missing_table_hint",
    "translate_db_error",
]

_PG_CONNECTION_LOST_SQLSTATES: frozenset[str] = frozenset(
    {"08000", "08003", "08006", "57P01", "57P02", "57P03"}
)

_DISCONNECT_SUBSTRINGS: tuple[str, ...] = (
    "connection is closed",
    "server closed the connection",
    "consuming input failed",
    "broken pipe",
    "eof detected",
    "connection reset by peer",
    "terminating connection",
)


class DBError(KaruError):
    """Base exception for all Karu database errors."""

    status_code: int = 500
    callsite: str | None = None


class NotFoundError(DBError):
    """Raised when a query expecting a single row finds zero rows. A request answers 404."""

    status_code: int = 404

    def http_error(self) -> HttpError:
        """What a request answers. ``str(self)`` keeps the database's message, for logs."""
        return HttpNotFoundError()


class MultipleRowsError(DBError):
    """Raised when a query expecting a single row finds more than one row."""


class UniqueViolationError(DBError):
    """Raised when a unique or primary key constraint is violated. A request answers 409."""

    status_code: int = 409

    def http_error(self) -> HttpError:
        """What a request answers. ``str(self)`` keeps the database's message, for logs."""
        return ConflictError("This already exists.")


class ForeignKeyViolationError(DBError):
    """Raised when a foreign key constraint is violated. A request answers 409."""

    status_code: int = 409
    is_foreign_key: bool = True
    """Lets code that doesn't import this module tell it from other conflicts."""

    def http_error(self) -> HttpError:
        """What a request answers. ``str(self)`` keeps the database's message, for logs."""
        return ConflictError(
            "This refers to something that doesn't exist, or something else still refers to it."
        )


class NotNullViolationError(DBError):
    """Raised when a NOT NULL constraint is violated."""


class CheckViolationError(DBError):
    """Raised when a CHECK constraint is violated."""


class NulCharacterError(DBError):
    """Raised when PostgreSQL refuses a text with a NUL character. A request answers 400."""

    status_code: int = 400

    def http_error(self) -> HttpError:
        """What a request answers. ``str(self)`` keeps the database's message, for logs."""
        return BadRequestError("The input holds a NUL character.")


class ConnectionLostError(DBError):
    """Raised when the database connection is lost or invalidated."""


class TransactionConcurrencyError(DBError):
    """Raised when concurrent operations attempt to share one active transaction."""


class DialectCapabilityError(DBError):
    """Raised when a requested URL scheme or feature is unsupported by the dialect."""


class InvalidIdentifierError(DBError):
    """Raised when an SQL identifier fails validation."""


_SQLITE_VIOLATIONS: Mapping[str, type[DBError]] = MappingProxyType(
    {
        "SQLITE_CONSTRAINT_UNIQUE": UniqueViolationError,
        "SQLITE_CONSTRAINT_PRIMARYKEY": UniqueViolationError,
        "SQLITE_CONSTRAINT_ROWID": UniqueViolationError,
        "SQLITE_CONSTRAINT_FOREIGNKEY": ForeignKeyViolationError,
        "SQLITE_CONSTRAINT_NOTNULL": NotNullViolationError,
        "SQLITE_CONSTRAINT_CHECK": CheckViolationError,
    }
)


def _extract_orig(exc: BaseException) -> BaseException | None:
    orig = getattr(exc, "orig", None)
    if isinstance(orig, BaseException):
        return orig
    cause = exc.__cause__
    if isinstance(cause, BaseException):
        return cause
    return None


def _extract_sqlstate(exc: BaseException) -> str | None:
    for candidate in (exc, _extract_orig(exc)):
        if candidate is None:
            continue
        state = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
        if isinstance(state, str) and state:
            return state
    return None


def _message_of(exc: BaseException) -> str:
    """Return the driver's message. SQLAlchemy's own text adds the SQL and its parameters."""
    orig = _extract_orig(exc)
    if isinstance(exc, DBAPIError) and orig is not None:
        return str(orig).lower()
    return " ".join(str(e) for e in (exc, orig) if e is not None).lower()


def is_unusable_value(exc: Exception) -> bool:
    """Return True if a value doesn't fit the column's type or range, so no row can have it."""
    if (_extract_sqlstate(exc) or "").startswith("22"):  # PostgreSQL's class for such values
        return True
    # The sqlite3 module raises OverflowError, which SQLAlchemy passes on as it is.
    causes = (exc, exc.__cause__, getattr(exc.__cause__, "orig", None))
    if any(isinstance(cause, (DataError, OverflowError)) for cause in causes):
        return True
    # A driver's own error, which has no SQLSTATE if the driver itself refused the value.
    return any(kind.__name__ == "DataError" for cause in causes for kind in type(cause).__mro__)


def is_connection_lost(exc: BaseException) -> bool:
    """Return True if exc indicates a dropped, closed, or invalidated DB connection."""
    if isinstance(exc, (ConnectionLostError, ConnectionResetError, BrokenPipeError)):
        return True
    orig = _extract_orig(exc)
    if isinstance(orig, (ConnectionResetError, BrokenPipeError)):
        return True
    if isinstance(exc, DBAPIError) and exc.connection_invalidated is True:
        return True
    sqlstate = _extract_sqlstate(exc)
    if sqlstate is not None:  # the server answered, and its message can quote row data
        return sqlstate in _PG_CONNECTION_LOST_SQLSTATES
    msg = _message_of(exc)
    return any(marker in msg for marker in _DISCONNECT_SUBSTRINGS)


def _is_nul_refusal(exc: BaseException) -> bool:
    """Whether PostgreSQL has no such text. Its driver refuses a parameter, the server JSONB."""
    if not isinstance(exc, DataError):
        return False
    sqlstate, message = _extract_sqlstate(exc), _message_of(exc)
    if sqlstate is None:
        return "cannot contain nul" in message
    return sqlstate == "22P05" and "\\u0000 cannot be converted" in message


def is_database_away(exc: BaseException) -> bool:
    """Return True if the database can't be reached, has no free connection, or is locked."""
    if is_connection_lost(exc):
        return True
    error = exc.__cause__ if isinstance(exc, DBError) else exc
    if isinstance(error, PoolTimeoutError):
        return True
    if not isinstance(error, OperationalError):
        return False
    if isinstance(name := getattr(error.orig, "sqlite_errorname", None), str):
        return name.startswith(("SQLITE_BUSY", "SQLITE_LOCKED"))
    # Without an SQLSTATE no server answered. 53300 means too many connections.
    return _extract_sqlstate(error) in (None, "53300")


def _translate_constraint(exc: BaseException, dialect: str) -> DBError | None:
    if dialect == "postgresql":
        sqlstate = _extract_sqlstate(exc)
        if sqlstate == "23505":
            return UniqueViolationError(str(exc))
        if sqlstate in ("23503", "23001"):  # PostgreSQL 18 has the second for ON DELETE RESTRICT
            return ForeignKeyViolationError(str(exc))
        if sqlstate == "23502":
            return NotNullViolationError(str(exc))
        if sqlstate == "23514":
            return CheckViolationError(str(exc))
        if _is_nul_refusal(exc):
            return NulCharacterError(str(exc))
    name = getattr(_extract_orig(exc) or exc, "sqlite_errorname", None)
    if name == "SQLITE_CONSTRAINT_TRIGGER" and "foreign key constraint failed" in _message_of(exc):
        name = "SQLITE_CONSTRAINT_FOREIGNKEY"  # how SQLite reports ON DELETE RESTRICT
    violation = _SQLITE_VIOLATIONS.get(name) if isinstance(name, str) else None
    return violation(str(exc)) if violation is not None else None


_INTERNAL_CALLSITE_MARKERS: tuple[str, ...] = (
    "/karu/db/",
    "/karu/orm/",
    "/karu/schema/",
    "/karu/migrate/",
    "/sqlalchemy/",
    "/aiosqlite/",
    "/psycopg/",
    "/asyncio/",
    "/contextlib.py",
)


def _is_internal_frame(filename: str) -> bool:
    normalized = filename.replace("\\", "/")
    return any(marker in normalized for marker in _INTERNAL_CALLSITE_MARKERS)


def _first_app_frame(frame: object) -> str | None:
    while frame is not None:
        code = getattr(frame, "f_code", None)
        if code is not None and not _is_internal_frame(code.co_filename):
            return f"{code.co_filename}:{getattr(frame, 'f_lineno', 0)} in {code.co_name}"
        frame = getattr(frame, "f_back", None)
    return None


def _capture_app_callsite() -> str | None:
    """Return ``file:line in func`` for the first stack frame outside DB/ORM internals."""
    if (hit := _first_app_frame(sys._getframe(1))) is not None:
        return hit

    # SQLAlchemy async sessions run listeners inside greenlet_spawn, whose C stack stops at
    # _concurrency_py3k.py; walk parent greenlets first (exact frame chain on Python 3.12-3.14).
    if (greenlet_mod := sys.modules.get("greenlet")) is not None:
        getcurrent = getattr(greenlet_mod, "getcurrent", None)
        if callable(getcurrent):
            parent = getattr(getcurrent(), "parent", None)
            while parent is not None:
                if (hit := _first_app_frame(getattr(parent, "gr_frame", None))) is not None:
                    return hit
                parent = getattr(parent, "parent", None)

    import asyncio

    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    if task is not None:
        coro_frames = []
        coro: object = task.get_coro()
        while coro is not None:
            if (cframe := getattr(coro, "cr_frame", None)) is not None:
                coro_frames.append(cframe)
            coro = getattr(coro, "cr_await", None)
        for cframe in reversed(coro_frames):
            if not _is_internal_frame(cframe.f_code.co_filename):
                return f"{cframe.f_code.co_filename}:{cframe.f_lineno} in {cframe.f_code.co_name}"
        for tframe in reversed(task.get_stack()):
            if not _is_internal_frame(tframe.f_code.co_filename):
                return f"{tframe.f_code.co_filename}:{tframe.f_lineno} in {tframe.f_code.co_name}"
    return None


_CLOSED_SESSION_TX_MARKER = "can't operate on closed transaction inside context manager"
_CLOSED_SESSION_TX_HINT = (
    "db.session() manages and commits its transaction automatically on exit; "
    "use await session.flush() instead of await session.commit() to assign primary keys "
    "or query again inside the block."
)


def translate_db_error(exc: BaseException, dialect: str) -> DBError:
    """Map a driver or SQLAlchemy exception to a typed DBError subclass."""
    if isinstance(exc, DBError):
        if getattr(exc, "callsite", None) is None:
            exc.callsite = _capture_app_callsite()
        return exc
    if isinstance(exc, NoResultFound):
        translated: DBError = NotFoundError(str(exc))
    elif isinstance(exc, MultipleResultsFound):
        translated = MultipleRowsError(str(exc))
    elif (mapped := _translate_constraint(exc, dialect)) is not None:
        translated = mapped
    elif is_connection_lost(exc):
        translated = ConnectionLostError(str(exc))
    elif isinstance(exc, InvalidRequestError) and _CLOSED_SESSION_TX_MARKER in str(exc).lower():
        translated = DBError(f"{_CLOSED_SESSION_TX_HINT} Original error: {exc}")
    else:
        translated = DBError(str(exc))
    translated.callsite = _capture_app_callsite()
    return translated


@contextmanager
def missing_table_hint(tables: Collection[str], hint: str) -> Generator[None]:
    """Add ``hint`` to a database error that says one of ``tables`` does not exist."""
    try:
        yield
    except DBError as exc:
        text = str(exc).lower()
        missing = "no such table" in text or "does not exist" in text
        if missing and any(table.lower() in text for table in tables):
            wrapped = DBError(f"{hint} Original error: {exc}")
            wrapped.callsite = exc.callsite
            raise wrapped from exc
        raise
