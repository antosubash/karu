"""Application-level errors."""

from __future__ import annotations

from typing import Any


class BidRejected(Exception):  # noqa: N818 - domain signal, rendered as JSON by the handler
    """A bid (or close) was refused for a business reason."""

    def __init__(self, code: str, message: str, status: int = 422, **extra: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.extra = extra

    def payload(self) -> dict[str, Any]:
        return {"error": self.message, "code": self.code, **self.extra}
