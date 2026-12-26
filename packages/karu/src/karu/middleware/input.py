"""Lazy input normalization middleware for string trimming and empty-string conversion."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from karu._internal.hostpattern import matches_wildcard
from karu._internal.password_fields import PASSWORD_FIELDS, spelling
from karu.middleware.base import Next
from karu.web.input import changes_edges_only
from karu.web.request import Request
from karu.web.response import Response

DEFAULT_TRIM_EXCEPT: frozenset[str] = PASSWORD_FIELDS
_NEVER_TRIMMED = frozenset(map(spelling, DEFAULT_TRIM_EXCEPT))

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

    @changes_edges_only
    def _transform(self, path: str, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        if spelling(path.rsplit(".", 1)[-1]) in _NEVER_TRIMMED:
            return value
        if _is_excepted(path, self._except):
            return value
        return value.strip()

    async def handle(self, request: Request, next: Next) -> Response:
        request.transform(self._transform)
        return await next(request)


class EmptyToNone:
    """One request's empty strings turned into ``None``, and where that happened."""

    __slots__ = ("_except", "paths")

    def __init__(self, except_: tuple[str, ...]) -> None:
        self._except = except_
        self.paths: set[str] = set()
        """Dotted paths of the fields that the client left blank."""

    @changes_edges_only
    def transform(self, path: str, value: Any) -> Any:
        if not isinstance(value, str) or value != "" or _is_excepted(path, self._except):
            return value
        self.paths.add(path)
        return None


class ConvertEmptyStrings:
    """Register a lazy transform converting empty string inputs to None.

    Validation gives a blank field its default when the field has one and refuses ``None``.
    """

    def __init__(self, *, except_: Sequence[str] = ()) -> None:
        self._except: tuple[str, ...] = tuple(except_)

    async def handle(self, request: Request, next: Next) -> Response:
        request.transform(EmptyToNone(self._except).transform)
        return await next(request)
