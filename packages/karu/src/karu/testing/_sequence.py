"""Answers handed out in order, for ``HttpFake.sequence()`` and ``ProcessFake.sequence()``."""

from __future__ import annotations

from collections.abc import Callable, Iterable

__all__ = ["in_order"]


def in_order[T](items: Iterable[T], label: str, *, repeat_last: bool) -> Callable[[], T]:
    """Return a function that gives the next item, then the last one again or an error."""
    answers = list(items)
    if not answers:
        raise ValueError(f"{label} needs at least one item.")
    remaining = iter(answers)

    def take() -> T:
        for item in remaining:
            return item
        if repeat_last:
            return answers[-1]
        raise AssertionError(f"{label} is exhausted.")

    return take
