"""Lazy input normalization middleware for string trimming and empty-string conversion."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from karu._internal.hostpattern import matches_wildcard
from karu.middleware.base import Next
from karu.web.request import Request
from karu.web.response import Response

DEFAULT_TRIM_EXCEPT: frozenset[str] = frozenset(
    {
        "password",
        "password_confirmation",
        "current_password",
        "new_password",
        "new_password_confirmation",
    }
)

__all__ = ["DEFAULT_TRIM_EXCEPT", "ConvertEmptyStrings", "TrimStrings"]


def _is_excepted(path: str, patterns: tuple[str, ...]) -> bool:
    leaf = path.rsplit(".", 1)[-1]
    for pattern in patterns:
        if matches_wildcard(path, pattern):
            return True
        if "." not in pattern and matches_wildcard(leaf, pattern):
            return True
    return False


class TrimStrings:
    """Register a lazy transform trimming outer whitespace on non-exempt string inputs."""

    def __init__(self, *, except_: Sequence[str] = ()) -> None:
        self._except: tuple[str, ...] = tuple(except_)

    def _transform(self, path: str, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        leaf = path.rsplit(".", 1)[-1].lower()
        if leaf in DEFAULT_TRIM_EXCEPT:
            return value
        if _is_excepted(path, self._except):
            return value
        return value.strip()

    async def handle(self, request: Request, next: Next) -> Response:
        request.transform(self._transform)
        return await next(request)


class ConvertEmptyStrings:
    """Register a lazy transform converting empty string inputs to None."""

    def __init__(self, *, except_: Sequence[str] = ()) -> None:
        self._except: tuple[str, ...] = tuple(except_)

    def _transform(self, path: str, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        if _is_excepted(path, self._except):
            return value
        return None if value == "" else value

    async def handle(self, request: Request, next: Next) -> Response:
        request.transform(self._transform)
        return await next(request)
