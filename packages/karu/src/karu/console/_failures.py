"""Say in a few lines why a command could not reach or change what it works on."""

from __future__ import annotations

import re
from collections.abc import Collection

from karu.log.scrubber import scrub_value

__all__ = ["service_failure"]

# Errors of these packages come from the database or Redis.
_SERVICE_PACKAGES = frozenset({"sqlalchemy", "redis", "psycopg", "sqlite3", "aiosqlite"})
# Not PostgreSQL's 'column "x" of relation "y" does not exist', which is about the column.
_MISSING_TABLE = re.compile(r'no such table|(?<!of )relation "[^"]*" does not exist')
# What a known failure says (lower case), and what to do about it. A failure that matches none
# of these may well be a mistake in the code, so it keeps its traceback.
_REMEDIES = (
    (re.compile(r'database "[^"]*" does not exist'), "Create the database first."),
    (
        re.compile(r"connection refused|could not connect|connecting to|connection failed"),
        "Is the server running, and is the URL in your settings right?",
    ),
    (
        re.compile(r"unable to open database"),
        "Does the folder of the DB_URL file exist and allow writing?",
    ),
    (
        re.compile(r"not null constraint|not-null constraint|without a default|contains null"),
        "A column that can't be empty has no value: give a new column a default, or make it "
        "nullable().",
    ),
    (re.compile(r"unique constraint"), "A value that has to be unique is there already."),
)


def _remedy(command: str, cause: str) -> str | None:
    if _MISSING_TABLE.search(cause):
        if command.startswith("migrate"):
            return "Does an earlier migration create that table?"
        return "Run `karu migrate`."
    return next((remedy for sign, remedy in _REMEDIES if sign.search(cause)), None)


def service_failure(
    command: str, exc: BaseException, *, secret_keys: Collection[str] = ()
) -> str | None:
    """The cause and remedy of a known database or connection error, else ``None``."""
    package = type(exc).__module__.partition(".")[0]
    # By name: karu.db can't be imported without the "db" extra.
    from_karu_db = any(cls.__module__ == "karu.db.errors" for cls in type(exc).__mro__)
    if not (from_karu_db or isinstance(exc, ConnectionError) or package in _SERVICE_PACKAGES):
        return None
    text = str(exc).strip()
    cause = text.splitlines()[0] if text else type(exc).__name__
    remedy = _remedy(command, cause.lower())
    if remedy is None:
        if not isinstance(exc, ConnectionError):
            return None
        remedy = "Is the server running, and is the URL in your settings right?"
    lines = [
        *getattr(exc, "__notes__", ()),
        f"{type(exc).__name__}: {cause}",
        remedy,
        "Set KARU_TRACEBACK=1 to see the full error.",
    ]
    return str(scrub_value("\n".join(lines), extra_secret_keys=secret_keys))
