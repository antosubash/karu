"""Karu console command protocol, built-in commands, and runner."""

from karu.console._args import flag_value, has_flag, parse_options, positional_args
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
from karu.console.command import ChoicesFn, Command, ConsoleContext, InputFn, SearchFn
from karu.console.runner import Console

__all__ = [
    "ChoicesFn",
    "Command",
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
    "flag_value",
    "has_flag",
    "parse_options",
    "positional_args",
    "write_env_key",
]
