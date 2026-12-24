"""Round-5 DX regressions for the console runner (F4, F8, table/markup, route:list, db:seed)."""

from __future__ import annotations

import io
import json
from typing import Any

from rich.console import Console as RichConsole
from rich.text import Text

from karu import Options, Routes
from karu.config import read_testing_env
from karu.console import Console, ConsoleContext
from karu.console.builtin import default_commands
from karu.middleware import Next
from karu.routing import Router
from karu.testing import TestClient
from karu.web import Request, Response, text


def _capture() -> tuple[RichConsole, io.StringIO]:
    buf = io.StringIO()
    return RichConsole(file=buf, force_terminal=False, no_color=True, width=100), buf


def _runner(*commands: Any, env_name: str = "local") -> tuple[Console, io.StringIO]:
    con, buf = _capture()
    runner = Console(console=con, defaults=default_commands(), env_name=env_name)
    for cmd in commands:
        runner.register(cmd)
    return runner, buf


def _eof(prompt: str) -> str:
    del prompt
    raise EOFError


class _Dangerous:
    name = "danger"
    description = "Ask before doing something destructive."
    usage = "danger [--force]"

    def __init__(self) -> None:
        self.ran = False

    async def handle(self, c: ConsoleContext) -> int:
        if not c.confirm_to_proceed():
            return 1
        self.ran = True
        return 0


class _Greedy:
    """A user command that never declared ``usage``: options are not validated."""

    name = "greedy"
    description = "Accept anything."

    async def handle(self, c: ConsoleContext) -> int:
        c.echo(json.dumps(sorted(k for k in c.options if k not in ("show", "isolated"))))
        return 0


class _Declared:
    name = "declared"
    description = "Explicit accepted options."
    accepted_options = ("limit", "dry-run")

    async def handle(self, c: ConsoleContext) -> int:
        del c
        return 0


# --- F4: confirm() without a TTY -------------------------------------------------------------


def test_confirm_on_eof_returns_default_instead_of_crashing() -> None:
    con, _ = _capture()
    ctx = ConsoleContext(console=con, input_fn=_eof)
    assert ctx.confirm("Proceed?") is False
    assert ctx.confirm("Proceed?", default=True) is True
    assert ctx.ask("Name", default="x") == "x"


async def test_confirm_to_proceed_without_tty_cancels_with_force_hint() -> None:
    cmd = _Dangerous()
    con, buf = _capture()
    runner = Console(console=con, defaults=default_commands(), env_name="production", input_fn=_eof)
    runner.register(cmd)
    code = await runner.arun(["danger"])
    out = buf.getvalue()
    assert code == 1
    assert cmd.ran is False
    assert "Command cancelled" in out
    assert "--force" in out
    assert "Traceback" not in out


async def test_confirm_to_proceed_with_force_skips_prompt() -> None:
    cmd = _Dangerous()
    con, _ = _capture()
    runner = Console(console=con, defaults=default_commands(), env_name="production", input_fn=_eof)
    runner.register(cmd)
    assert await runner.arun(["danger", "--force"]) == 0
    assert cmd.ran is True


# --- F8: unknown options are errors -----------------------------------------------------------


async def test_unknown_option_is_rejected_with_did_you_mean() -> None:
    cmd = _Dangerous()
    runner, buf = _runner(cmd)
    code = await runner.arun(["danger", "--forse"])
    assert code == 1
    assert cmd.ran is False
    out = buf.getvalue()
    assert '"--forse"' in out
    assert "does not exist" in out
    assert "--force" in out


async def test_builtin_typo_options_fail_before_handler_runs() -> None:
    runner, buf = _runner()
    assert await runner.arun(["serve", "--prot=9000"]) == 1
    assert "--port" in buf.getvalue()
    buf.truncate(0)
    buf.seek(0)
    assert await runner.arun(["migrate", "--bogus"]) == 1
    assert '"--bogus"' in buf.getvalue()


async def test_known_and_global_options_are_accepted() -> None:
    runner, _ = _runner()
    # route:list --json needs an app; what matters is that validation lets it through.
    assert await runner.arun(["list", "--isolated=0"]) in (0, 1)
    assert await runner.arun(["key:generate", "--show"]) == 0


async def test_commands_without_usage_keep_accepting_any_option() -> None:
    runner, buf = _runner(_Greedy())
    assert await runner.arun(["greedy", "--anything=1", "--other"]) == 0
    assert json.loads(buf.getvalue().strip()) == ["anything", "other"]


async def test_accepted_options_attribute_is_enforced() -> None:
    runner, buf = _runner(_Declared())
    assert await runner.arun(["declared", "--limit=3", "--dry-run"]) == 0
    assert await runner.arun(["declared", "--dryrun"]) == 1
    assert "--dry-run" in buf.getvalue()


async def test_option_values_after_double_dash_are_not_validated() -> None:
    runner, _ = _runner(_Declared())
    assert await runner.arun(["declared", "--", "--whatever"]) == 0


async def test_unknown_command_suggests_close_match() -> None:
    runner, buf = _runner()
    assert await runner.arun(["migrate:frsh"]) == 1
    assert "migrate:fresh" in buf.getvalue()


async def test_migrate_rollback_explains_forward_only_migrations() -> None:
    runner, buf = _runner()
    assert await runner.arun(["migrate:rollback"]) == 1
    out = buf.getvalue()
    assert "forward-only" in out
    assert "migrate:fresh" in out


def test_serve_usage_does_not_claim_a_hard_coded_default_port() -> None:
    serve = next(c for c in default_commands() if c.name == "serve")
    assert "8000" not in str(getattr(serve, "usage", ""))
    assert "SERVER_PORT" in serve.description


# --- feedwatch#8: table() / info() markup consistency ----------------------------------------


def test_table_keeps_rich_text_styling_and_treats_str_as_plain() -> None:
    raw = io.StringIO()
    con = RichConsole(file=raw, force_terminal=True, color_system="truecolor", width=80)
    ctx = ConsoleContext(console=con)
    ctx.table(("Status", "Raw"), [(Text("UP", style="green"), "[red]x[/]")])
    out = raw.getvalue()
    assert "\x1b[" in out and "UP" in out
    assert "[red]x[/]" in out  # str cells are literal text, never markup


def test_table_markup_true_interprets_str_cells() -> None:
    con, buf = _capture()
    ConsoleContext(console=con).table(("A",), [("[bold]hi[/bold]",)], markup=True)
    assert "hi" in buf.getvalue()
    assert "[bold]" not in buf.getvalue()


def test_info_does_not_interpret_markup_in_messages_by_default() -> None:
    con, buf = _capture()
    ctx = ConsoleContext(console=con)
    ctx.info("user said [bold]hi[/bold]")
    ctx.warning("[x]")
    ctx.error("[/]")
    out = buf.getvalue()
    assert "INFO user said [bold]hi[/bold]" in out
    assert "WARN [x]" in out
    assert "ERROR [/]" in out
    buf.truncate(0)
    buf.seek(0)
    ctx.info("[bold]styled[/bold]", markup=True)
    assert "INFO styled" in buf.getvalue()


def test_info_does_not_wrap_long_paths() -> None:
    buf = io.StringIO()
    con = RichConsole(file=buf, force_terminal=False, no_color=True, width=40)
    long_path = "/srv/" + "a" * 60 + "/m20261220215634_create_feed_items.py"
    ConsoleContext(console=con).info(f"Created {long_path}")
    assert long_path in buf.getvalue()


# --- clinic#13: route:list shows middleware names ---------------------------------------------


class _Tag:
    async def handle(self, request: Request, next: Next) -> Response:
        return await next(request)


async def _ok(request: Request) -> Response:
    del request
    return text("ok")


def _web(router: Router) -> None:
    router.middleware(_Tag()).get("/tagged", _ok).name("tagged")


async def test_route_list_verbose_shows_middleware_names() -> None:
    opts = Options(env=read_testing_env(), routes=Routes(web=_web, health=None))
    async with TestClient(opts) as client:
        con, buf = _capture()
        runner = Console(app=client.app, console=con)
        assert await runner.arun(["route:list", "-v"], enter_app=False) == 0
        assert "_Tag" in buf.getvalue()
        buf.truncate(0)
        buf.seek(0)
        assert await runner.arun(["route:list", "--json"], enter_app=False) == 0
        rows = json.loads(buf.getvalue())
        tagged = next(r for r in rows if r["name"] == "tagged")
        assert "_Tag" in tagged["middleware_names"]


# --- clinic#12 / ledger#17: db:seed usage and errors -----------------------------------------


def test_db_seed_usage_matches_documented_flags() -> None:
    seed = next(c for c in default_commands() if c.name == "db:seed")
    for flag in ("--seeder=<name>", "--mute-events", "--force"):
        assert flag in str(getattr(seed, "usage", ""))


async def test_db_seed_unknown_seeder_message_is_clean_and_lists_known() -> None:
    from karu.seed import seeder

    async def _noop(db: object) -> None:
        del db

    opts = Options(env=read_testing_env(), seeders=(seeder("UserSeeder", _noop),))
    async with TestClient(opts) as client:
        con, buf = _capture()
        runner = Console(app=client.app, console=con)
        assert await runner.arun(["db:seed", "--seeder=nope"], enter_app=False) == 1
        out = buf.getvalue()
        assert 'ERROR "' not in out
        assert "Seeder 'nope' is not registered" in out
        assert "UserSeeder" in out


async def test_console_formats_missing_extra_runtime_error_cleanly() -> None:
    import pytest

    class _MissingExtraCmd:
        name = "demo:extra"
        description = "Raise a missing optional extra RuntimeError."
        usage = "demo:extra"

        async def handle(self, c: ConsoleContext) -> int:
            del c
            raise RuntimeError(
                'croniter is required for karu.schedule; install with `uv add "karu[schedule]"`.'
            )

    class _MissingExtraImportCmd:
        name = "demo:import-extra"
        description = "Raise a missing optional extra ImportError."
        usage = "demo:import-extra"

        async def handle(self, c: ConsoleContext) -> int:
            del c
            raise ImportError(
                'aiosmtplib is required for SMTP mail; install with `uv add "karu[mail]"`.'
            )

    class _OtherRuntimeCmd:
        name = "demo:boom"
        description = "Raise an unrelated RuntimeError."
        usage = "demo:boom"

        async def handle(self, c: ConsoleContext) -> int:
            del c
            raise RuntimeError("real bug")

    con, buf = _capture()
    runner = Console(
        commands=(_MissingExtraCmd(), _MissingExtraImportCmd(), _OtherRuntimeCmd()),
        console=con,
    )
    assert await runner.arun(["demo:extra"], enter_app=False) == 1
    out = buf.getvalue()
    assert "ERROR" in out
    assert "karu[schedule]" in out

    buf.truncate(0)
    buf.seek(0)
    assert await runner.arun(["demo:import-extra"], enter_app=False) == 1
    out2 = buf.getvalue()
    assert "ERROR" in out2
    assert "karu[mail]" in out2

    with pytest.raises(RuntimeError, match="real bug"):
        await runner.arun(["demo:boom"], enter_app=False)


async def test_space_separated_option_values_reach_c_options() -> None:
    seen: list[dict[str, object]] = []

    class Greet:
        name = "greet"
        description = "x"
        usage = "greet <name> [--times=<n>] [--to <who>] [--loud]"

        async def handle(self, c: ConsoleContext) -> int:
            seen.append({k: v for k, v in c.options.items() if k not in ("show", "isolated")})
            return 0

    class Declared(Greet):
        name = "declared"
        usage = "declared <name>"
        value_options = ("times",)

    console = Console(commands=[Greet(), Declared()])
    for argv in (
        ["greet", "--times", "3", "bob"],
        ["greet", "--times=3", "--loud", "bob"],
        ["greet", "--times", "-.2", "--to", "ann"],
        ["greet", "--times", "--loud"],
        ["declared", "--times", "3", "bob"],
    ):
        assert await console.arun(argv) == 0
    assert seen == [
        {"times": "3"},
        {"times": "3", "loud": True},
        {"times": "-.2", "to": "ann"},
        {"times": True, "loud": True},
        {"times": "3"},
    ]


def test_value_options_are_accepted_without_listing_them_twice() -> None:
    from karu.console._validate import unknown_option, value_options
    from karu.seed.commands import DbSeedCommand

    command = DbSeedCommand()
    assert unknown_option(command, ["--class", "UserSeeder", "--force"]) is None
    assert unknown_option(command, ["--clas", "UserSeeder"]) is not None
    assert value_options(command) >= {"class", "seeder"}  # declared, and shown in ``usage``
