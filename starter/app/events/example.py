"""An example event; delete it once you have written your own."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ExampleEvent:
    """Something the application did."""

    id: int
