"""Questions about who may do what, which an app answers with a function or an ``Ability``."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from karu.auth import Ability, Decision

type Rule = Callable[..., bool | Decision | Awaitable[bool | Decision]]
"""Answers for the signed-in user, who is the first argument."""


def anyone(_: Any, /) -> bool:  # noqa: ANN401 - the app's user, of any class
    """Allow everyone who may use the panel."""
    return True


def ability(rule: Rule) -> Ability[Any]:
    """Return a rule in the form that ``authorize()`` takes."""
    return rule if isinstance(rule, Ability) else Ability(rule)
