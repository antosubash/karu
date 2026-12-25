"""Questions about who may do what, which an app answers with a function or an ``Ability``."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from karu.auth import Ability, Decision

type Rule = Callable[..., bool | Decision | Awaitable[bool | Decision]]
"""Answers for the signed-in user, who is the first argument. A record can be the second."""


def anyone(*_: Any) -> bool:  # noqa: ANN401 - the app's user and record
    """Allow everyone who may use the panel."""
    return True


def no_one(*_: Any) -> bool:  # noqa: ANN401 - the app's user and record
    """Allow nobody. This is what counts until the app says otherwise."""
    return False


def ability(rule: Rule) -> Ability[Any]:
    """Return a rule in the form that ``authorize()`` takes."""
    return rule if isinstance(rule, Ability) else Ability(rule)
