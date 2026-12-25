"""Database and connection errors from a command are one line with a remedy."""

from __future__ import annotations

import io
import sqlite3
from typing import Any

import pytest
from rich.console import Console as RichConsole

from karu import App, Options
from karu.config.env import read_testing_env
from karu.console import Console, ConsoleContext
from karu.migrate.migration import Migration


class _Failing:
    name = "boom"
    description = "Fail."
    with_ticks = False

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def handle(self, c: ConsoleContext) -> int:
        raise self.error


async def _run(command: str, *, show_traceback: bool = False, **options: Any) -> tuple[int, str]:
    out = io.StringIO()
    app = App(Options(env=read_testing_env(), **options))
    console = Console(
        app=app,
        commands=app.commands,
        console=RichConsole(file=out, force_terminal=False, width=200),
        show_traceback=show_traceback,
    )
    return await console.arun((command,)), out.getvalue()


async def test_a_failing_migration_is_named_with_a_remedy() -> None:
    async def _bad(schema: Any) -> None:
        await schema.db.table("nowhere").get()

    code, out = await _run("migrate", migrations=(Migration("2026_01_01_bad", _bad),))
    assert code == 1
    assert "While running migration 2026_01_01_bad." in out
    assert "earlier migration" in out and "Traceback" not in out


async def test_a_connection_error_says_what_to_check() -> None:
    command = _Failing(ConnectionRefusedError("Connection refused"))
    code, out = await _run("boom", commands=(command,))
    assert code == 1
    assert "boom failed." in out and "Is the server running" in out


async def test_a_mistake_in_a_command_keeps_its_traceback() -> None:
    with pytest.raises(KeyError):
        await _run("boom", commands=(_Failing(KeyError("oops")),))


async def test_the_traceback_can_be_asked_for() -> None:
    command = _Failing(sqlite3.OperationalError("no such table: x"))
    with pytest.raises(sqlite3.OperationalError):
        await _run("boom", commands=(command,), show_traceback=True)


async def test_migrate_status_lists_migrations_that_are_gone(tmp_path: Any) -> None:
    url = f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"

    async def _nothing(schema: Any) -> None: ...

    env = read_testing_env({"DB_URL": url})
    first = App(Options(env=env, migrations=(Migration("2026_01_01_gone", _nothing),)))
    assert await Console(app=first).arun(("migrate",)) == 0
    await first.close()
    out = io.StringIO()
    app = App(Options(env=env))
    console = Console(app=app, console=RichConsole(file=out, force_terminal=False, width=200))
    assert await console.arun(("migrate:status",)) == 0
    assert "2026_01_01_gone" in out.getvalue() and "Missing" in out.getvalue()


@pytest.mark.parametrize(
    "error",
    [
        sqlite3.OperationalError('near "SELEC": syntax error'),
        sqlite3.ProgrammingError("Incorrect number of bindings supplied."),
        sqlite3.ProgrammingError('column "x" of relation "users" does not exist'),
    ],
)
async def test_a_bad_query_keeps_its_traceback(error: Exception) -> None:
    with pytest.raises(type(error)):
        await _run("boom", commands=(_Failing(error),))


async def test_a_missing_database_is_not_a_missing_migration() -> None:
    command = _Failing(sqlite3.OperationalError('FATAL: database "app" does not exist'))
    code, out = await _run("boom", commands=(command,))
    assert code == 1
    assert "Create the database" in out and "karu migrate" not in out


async def test_secret_keys_of_the_app_are_redacted() -> None:
    command = _Failing(ConnectionError("Connection refused pin=1234"))
    _, out = await _run("boom", commands=(command,), log_secret_keys=("pin",))
    assert "1234" not in out


async def test_a_worker_that_dies_on_a_server_logs_its_traceback() -> None:
    logged: list[dict[str, Any]] = []

    class _Logger:
        def error(self, event: str, **fields: Any) -> None:
            logged.append(fields)

    command = _Failing(ConnectionError("Connection refused"))
    command.with_ticks = True
    app = App(Options(env=read_testing_env({"APP_ENV": "production"}), commands=(command,)))
    app.logger = _Logger()
    console = Console(app=app, commands=app.commands, console=RichConsole(file=io.StringIO()))
    assert await console.arun(("boom",)) == 1
    assert [fields["command"] for fields in logged] == ["boom"]
    assert isinstance(logged[0]["exc_info"], ConnectionError)
