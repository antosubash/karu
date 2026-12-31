"""Authorization rule helpers for ``karu-monitor``."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from karu.auth import Ability, Decision

__all__ = ["Rule", "ability", "anyone", "no_one"]

type Rule = Callable[..., bool | Decision | Awaitable[bool | Decision]]
"""Predicate checking whether a signed-in user may view or manage the monitor."""


def anyone(*_: Any) -> bool:  # noqa: ANN401 - app user type is arbitrary
    """Allow every signed-in user."""
    return True


def no_one(*_: Any) -> bool:  # noqa: ANN401 - app user type is arbitrary
    """Deny everyone. Default outside local development when no rule is given."""
    return False


def ability(rule: Rule) -> Ability[Any]:
    """Wrap ``rule`` as a Karu ``Ability`` if it is not one already."""
    return rule if isinstance(rule, Ability) else Ability(rule)
