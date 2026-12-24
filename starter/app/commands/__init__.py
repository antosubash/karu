"""Console commands for the Karu starter application, listed in `app/bootstrap.py`.

`python main.py make:command <Name>` adds new ones to this tuple.
"""

from __future__ import annotations

from app.commands.inspire import Inspire
from karu.console import Command

COMMANDS: tuple[Command, ...] = (Inspire(),)

__all__ = ["COMMANDS"]
