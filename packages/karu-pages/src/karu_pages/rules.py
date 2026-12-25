"""Questions about who may edit pages, answered with a function or an ``Ability``."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from karu.auth import Ability, Decision

type Rule = Callable[..., bool | Decision | Awaitable[bool | Decision]]
"""Answers for the signed-in user, who is the first argument."""


def anyone(*_: Any) -> bool:  # noqa: ANN401 - the app's user
    """Allow any signed-in user to use the page builder."""
    return True


def no_one(*_: Any) -> bool:  # noqa: ANN401 - the app's user
    """Allow nobody. This is the default until the app configures ``can_edit``."""
    return False


def ability(rule: Rule) -> Ability[Any]:
    """Return a rule in the form that ``authorize()`` takes."""
    return rule if isinstance(rule, Ability) else Ability(rule)
