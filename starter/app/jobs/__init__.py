"""Queued jobs for the Karu starter application, listed in `app/bootstrap.py`.

`python main.py make:job <Name>` adds new ones to this tuple.
"""

from __future__ import annotations

JOBS: tuple[type, ...] = ()

__all__ = ["JOBS"]
