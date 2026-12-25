"""``client.lottery()``: fixed lottery draws for the length of a ``with`` block."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import AbstractContextManager
from typing import Any

from karu.lottery import fix
from karu.testing._fakes import Fake

__all__ = ["LotteryFake"]


class LotteryFake(Fake):
    """Make draws return ``sequence`` while entered."""

    def __init__(self, sequence: Sequence[bool]) -> None:
        self._sequence = tuple(sequence)
        self._fixed: list[AbstractContextManager[Any]] = []

    def _install(self) -> None:
        fixed = fix(self._sequence)
        fixed.__enter__()
        self._fixed.append(fixed)

    def _uninstall(self) -> None:
        if self._fixed:
            self._fixed.pop().__exit__(None, None, None)
