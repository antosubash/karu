"""Karu console command protocol, built-in commands, and runner."""

from karu.console._click import help_text, parse_params
from karu.console.builtin import (
    HelpCommand,
    InfoCommand,
    KeyGenerateCommand,
    ListCommand,
    RouteListCommand,
    ServeCommand,
    default_commands,
    write_env_key,
)
from karu.console.command import (
    ChoicesFn,
    Command,
    CommandFinished,
    ConsoleContext,
    InputFn,
    SearchFn,
)
from karu.console.runner import Console

__all__ = [
    "ChoicesFn",
    "Command",
    "CommandFinished",
    "Console",
    "ConsoleContext",
    "HelpCommand",
    "InfoCommand",
    "InputFn",
    "KeyGenerateCommand",
    "ListCommand",
    "RouteListCommand",
    "SearchFn",
    "ServeCommand",
    "default_commands",
    "help_text",
    "parse_params",
    "write_env_key",
]
