"""Console commands for {{app_name}}, listed in `app/bootstrap.py`.

`python main.py make:command <Name>` adds new ones to this tuple.
"""

from __future__ import annotations

from karu.console import Command

from app.commands.inspire import Inspire

COMMANDS: tuple[Command, ...] = (Inspire(),)

__all__ = ["COMMANDS"]
