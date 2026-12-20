"""Immutable result value object for completed subprocess runs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Self

from karu.process.errors import ProcessError

__all__ = ["Result"]


@dataclass(frozen=True, slots=True)
class Result:
    """Captured outcome of a completed subprocess invocation."""

    command: str | tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str
    duration_ms: float

    @property
    def successful(self) -> bool:
        """True when the process exited with status 0."""
        return self.returncode == 0

    @property
    def failed(self) -> bool:
        """True when the process exited with a non-zero status."""
        return self.returncode != 0

    def ensure_successful(self) -> Self:
        """Raise ``ProcessError`` if the process failed, otherwise return ``self``."""
        if self.failed:
            raise ProcessError(self)
        return self
