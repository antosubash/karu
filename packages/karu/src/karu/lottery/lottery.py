"""Context-scoped lottery helper for probabilistic sampling and feature rollouts."""

from __future__ import annotations

import contextlib
import contextvars
import math
import secrets
from collections.abc import Callable, Generator, Sequence
from typing import Any, Self

__all__ = [
    "Lottery",
    "always_lose",
    "always_win",
    "fix",
    "odds",
]

_FLOAT_SCALE = 1 << 53


class _FixedSequence:
    """Deterministic cycling boolean sequence scoped to a single fix() block."""

    __slots__ = ("_index", "_values")

    def __init__(self, values: tuple[bool, ...]) -> None:
        if not values:
            raise ValueError("fix() requires a non-empty sequence of booleans.")
        self._values = values
        self._index = 0

    def next(self) -> bool:
        value = self._values[self._index % len(self._values)]
        self._index += 1
        return value


_override: contextvars.ContextVar[bool | _FixedSequence | None] = contextvars.ContextVar(
    "karu_lottery_override", default=None
)


def _validate_real(value: int | float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be an int or float.")
    as_float = float(value)
    if not math.isfinite(as_float):
        raise ValueError(f"{name} must be finite.")
    return as_float


def _validate_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int.")
    return value


class Lottery:
    """Probabilistic draw using unbiased ``secrets.randbelow`` sampling.

    Use ``always_win()``, ``always_lose()``, or ``fix(sequence)`` as context
    managers in tests to override outcomes without process-wide mutable state.
    """

    __slots__ = ("_chances", "_loser", "_out_of", "_winner")

    def __init__(self, chances: int | float, out_of: int | None = None) -> None:
        chances_f = _validate_real(chances, "chances")
        if chances_f < 0:
            raise ValueError("chances must be non-negative.")
        if out_of is None:
            if chances_f > 1:
                raise ValueError("chances must be between 0 and 1 when out_of is omitted.")
            self._chances: int | float = chances
            self._out_of: int | None = None
        else:
            out_of_int = _validate_int(out_of, "out_of")
            if out_of_int <= 0:
                raise ValueError("out_of must be greater than 0.")
            self._chances = chances
            self._out_of = out_of_int
        self._winner: Callable[[], Any] | None = None
        self._loser: Callable[[], Any] | None = None

    def winner(self, fn: Callable[[], Any]) -> Self:
        """Register the callback invoked when a draw wins."""
        self._winner = fn
        return self

    def loser(self, fn: Callable[[], Any]) -> Self:
        """Register the callback invoked when a draw loses."""
        self._loser = fn
        return self

    def _draw_bool(self) -> bool:
        override = _override.get()
        if isinstance(override, bool):
            return override
        if override is not None:
            return override.next()

        if self._out_of is not None and isinstance(self._chances, int):
            if self._chances <= 0:
                return False
            if self._chances >= self._out_of:
                return True
            return secrets.randbelow(self._out_of) < self._chances

        probability = (
            float(self._chances)
            if self._out_of is None
            else float(self._chances) / float(self._out_of)
        )
        if probability <= 0.0:
            return False
        if probability >= 1.0:
            return True
        return secrets.randbelow(_FLOAT_SCALE) < probability * _FLOAT_SCALE

    def _pick_one(self) -> Any:
        if self._draw_bool():
            return self._winner() if self._winner is not None else True
        return self._loser() if self._loser is not None else False

    def choose(self, times: int = 1) -> Any:
        """Perform ``times`` draws, returning one value when ``times == 1`` or a list."""
        count = _validate_int(times, "times")
        if count < 1:
            raise ValueError("times must be at least 1.")
        if count == 1:
            return self._pick_one()
        return [self._pick_one() for _ in range(count)]


def odds(chances: int | float, out_of: int | None = None) -> Lottery:
    """Create a ``Lottery`` with the given odds."""
    return Lottery(chances, out_of)


@contextlib.contextmanager
def always_win() -> Generator[None]:
    """Force all ``Lottery`` draws in the current context to win."""
    token = _override.set(True)
    try:
        yield
    finally:
        _override.reset(token)


@contextlib.contextmanager
def always_lose() -> Generator[None]:
    """Force all ``Lottery`` draws in the current context to lose."""
    token = _override.set(False)
    try:
        yield
    finally:
        _override.reset(token)


@contextlib.contextmanager
def fix(sequence: Sequence[bool]) -> Generator[None]:
    """Fix ``Lottery`` draws in the current context to cycle deterministically through sequence."""
    fixed = _FixedSequence(tuple(bool(item) for item in sequence))
    token = _override.set(fixed)
    try:
        yield
    finally:
        _override.reset(token)
