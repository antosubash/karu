"""Rules for who may make a team, for ``TeamsPackage(can_create=...)``."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from karu.auth import Decision

from karu_teams.accounts import is_unproven

__all__ = ["Rule", "is_verified", "no_one"]

type Rule = Callable[..., bool | Decision | Awaitable[bool | Decision]]
"""Answers for the signed-in user, who is the first argument. An ``Ability`` is one too."""


def is_verified(user: Any, *_: Any) -> bool:  # noqa: ANN401 - the app's user
    """Allow everyone, but not before they verified their address if the app asks for that."""
    return not is_unproven(user)


def no_one(*_: Any) -> bool:  # noqa: ANN401 - the app's user
    """Allow nobody."""
    return False
