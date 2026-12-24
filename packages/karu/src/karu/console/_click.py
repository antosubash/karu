"""Turns Karu commands into Click commands, which parse options and print help."""

from __future__ import annotations

import difflib
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any

import click

from karu.console.command import Command

__all__ = [
    "build_command",
    "help_text",
    "parse",
    "parse_params",
    "split_params",
    "unknown_command_message",
]

# Commands known from other frameworks that Karu leaves out on purpose, with what to use.
_REMOVED_HINTS = {
    "migrate:rollback": (
        "Karu migrations are forward-only (there is no down()). Write a new migration "
        "to undo a change, or use migrate:fresh to rebuild a development database."
    ),
    "migrate:reset": "Karu migrations are forward-only; use migrate:fresh in development.",
    "migrate:refresh": "Karu migrations are forward-only; use migrate:fresh in development.",
}


class _KaruCommand(click.Command):
    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        # Click would read the word after a bare --isolated as its exit code.
        end = args.index("--") if "--" in args else len(args)
        options = ["--isolated=0" if arg == "--isolated" else arg for arg in args[:end]]
        return super().parse_args(ctx, [*options, *args[end:]])


def build_command(
    command: Command,
    *,
    callback: Callable[..., Any] | None = None,
    echo: Callable[[str], None] = click.echo,
) -> click.Command:
    """Build the Click command for ``command.params`` and the options every command has."""

    def show_help(ctx: click.Context, _param: click.Parameter, wanted: bool) -> None:
        if wanted and not ctx.resilient_parsing:
            echo(ctx.get_help())
            ctx.exit()

    return _KaruCommand(
        command.name,
        callback=callback,
        help=command.description,
        add_help_option=False,
        params=[
            *getattr(command, "params", ()),
            click.Option(
                ["--force"],
                is_flag=True,
                help="Don't ask for confirmation in production, and overwrite existing files.",
            ),
            click.Option(
                ["--isolated"],
                type=int,
                metavar="[=CODE]",
                help="Skip the run, with this exit code (0), while another one is going.",
            ),
            click.Option(
                ["-h", "--help"],
                is_flag=True,
                is_eager=True,
                expose_value=False,
                callback=show_help,
                help="Show this message and exit.",
            ),
        ],
    )


def parse(
    command: Command, args: Sequence[str] = (), *, echo: Callable[[str], None] = click.echo
) -> click.Context:
    """Parse ``args``; raises ``click.UsageError``, or ``click.exceptions.Exit`` for ``--help``.

    Close the context when the command is done: that closes the files Click opened for it.
    """
    return build_command(command, echo=echo).make_context(command.name, list(args))


def split_params(params: Mapping[str, Any]) -> tuple[dict[str, Any], bool, int | None]:
    """Split parsed values into the command's own, ``--force`` and the ``--isolated`` code."""
    own = dict(params)
    return own, bool(own.pop("force", False)), own.pop("isolated", None)


def parse_params(command: Command, args: Sequence[str] = ()) -> dict[str, Any]:
    """Return the values ``handle()`` finds in ``c.params`` when it runs with ``args``."""
    return split_params(parse(command, args).params)[0]


def help_text(command: Command) -> str:
    """Return what ``<command> --help`` prints."""
    built = build_command(command)
    with click.Context(built, info_name=command.name) as ctx:
        return built.get_help(ctx)


def unknown_command_message(name: str, known: Collection[str]) -> str:
    """``Unknown command`` error with a did-you-mean suggestion or a removed-command hint."""
    message = f"Unknown command: {name}"
    hint = _REMOVED_HINTS.get(name)
    if hint is not None:
        return f"{message}. {hint}"
    close = difflib.get_close_matches(name, sorted(known), n=3, cutoff=0.6)
    if close:
        message += ". Did you mean " + " or ".join(f'"{c}"' for c in close) + "?"
    return message
