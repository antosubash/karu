"""Say in a line why a command could not reach or change what it works on."""

from __future__ import annotations

from karu.log.scrubber import scrub_value

__all__ = ["service_failure"]

# Errors of these packages come from the database or Redis, not from a mistake in a command.
_SERVICE_PACKAGES = frozenset({"sqlalchemy", "redis", "psycopg", "sqlite3", "aiosqlite"})
# What the error says (lower case), and what to do about it.
_REMEDIES = (
    (("no such table", "undefinedtable", "does not exist"), "Run `karu migrate`."),
    (
        ("connection refused", "could not connect", "connecting to", "connection failed"),
        "Is the server running, and is the URL in your settings right?",
    ),
    (("unable to open database",), "Does the folder of the DB_URL file exist and allow writing?"),
    (
        ("not null constraint", "not-null constraint", "without a default", "contains null"),
        "Give the new column a default, or make it nullable().",
    ),
    (("unique constraint",), "The row is already there."),
)


def service_failure(exc: BaseException) -> str | None:
    """The cause and remedy of a database or connection error, or ``None`` for any other."""
    package = type(exc).__module__.partition(".")[0]
    # By name: karu.db can't be imported without the "db" extra.
    from_karu_db = any(cls.__module__ == "karu.db.errors" for cls in type(exc).__mro__)
    if not (from_karu_db or isinstance(exc, ConnectionError) or package in _SERVICE_PACKAGES):
        return None
    text = str(exc).strip()
    cause = text.splitlines()[0] if text else type(exc).__name__
    lines = [*getattr(exc, "__notes__", ()), f"{type(exc).__name__}: {cause}"]
    lower = cause.lower()
    lines += [remedy for signs, remedy in _REMEDIES if any(sign in lower for sign in signs)][:1]
    lines.append("Re-run with --traceback or KARU_TRACEBACK=1 for the full error.")
    return str(scrub_value("\n".join(lines)))
